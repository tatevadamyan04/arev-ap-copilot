"""The one place that talks to an LLM provider.

The rest of the code depends only on the LLMClient protocol, so swapping
provider means adding a class here and changing LLM_PROVIDER in .env.
Tests use FakeLLMClient and need no API key.

The LLM is used only to: transcribe images into numbered lines, extract fields
into a schema, choose among given PO line ids, phrase supplier queries, and
turn founder comments into structured rules. It never decides an outcome.

On temperature: current Claude models reject `temperature`, `top_p` and
`top_k` with a 400. Determinism comes from a JSON schema the reply must match
plus a low effort setting, not from a sampling parameter.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import anthropic
from tenacity import (
    retry, retry_if_exception_type, stop_after_attempt, wait_exponential,
)

from arev_ap.config import Settings

#: How hard the model should work. Extraction is copying, not reasoning.
DEFAULT_EFFORT = "low"

#: Transient failures worth retrying. A 400 or 401 is not retried: resending an
#: unacceptable request three times just wastes money.
TRANSIENT = (
    anthropic.APIConnectionError,
    anthropic.APITimeoutError,
    anthropic.RateLimitError,
    anthropic.InternalServerError,
)

API_ATTEMPTS = 3


def _openai_transient() -> tuple[type[Exception], ...]:
    """Retryable OpenAI-SDK errors, if that SDK is installed."""
    try:
        import openai
    except ImportError:  # pragma: no cover - the SDK is optional
        return ()
    return (openai.APIConnectionError, openai.APITimeoutError,
            openai.RateLimitError, openai.InternalServerError)


OPENAI_TRANSIENT = _openai_transient() or (TimeoutError,)


@dataclass(frozen=True)
class LLMResponse:
    """One model reply, with the usage needed for the run log."""

    text: str
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""
    cached: bool = False


def cost_usd(response: LLMResponse, settings: Settings) -> Decimal:
    """What this reply cost, from the prices in .env. Cached replies cost nothing."""
    if response.cached:
        return Decimal(0)
    million = Decimal(1_000_000)
    return (
        Decimal(response.tokens_in) / million * settings.price_in_per_mtok
        + Decimal(response.tokens_out) / million * settings.price_out_per_mtok
    )


@runtime_checkable
class LLMClient(Protocol):
    """Everything the pipeline is allowed to ask a model to do."""

    def complete(self, system: str, user: str, *, max_tokens: int = 8192,
                 schema: dict[str, Any] | None = None) -> LLMResponse:
        """Answer a text prompt. With `schema`, the reply must be JSON matching it."""
        ...

    def describe_image(self, system: str, user: str, image_bytes: bytes, media_type: str,
                       *, max_tokens: int = 8192,
                       schema: dict[str, Any] | None = None) -> LLMResponse:
        """Answer a prompt about one image (used to transcribe scans and photos)."""
        ...


class AnthropicClient:
    """LLMClient backed by the Anthropic Messages API."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client = anthropic.Anthropic(
            api_key=settings.llm_api_key or os.getenv("ANTHROPIC_API_KEY") or None
        )

    def complete(self, system: str, user: str, *, max_tokens: int = 8192,
                 schema: dict[str, Any] | None = None) -> LLMResponse:
        return self._send(
            model=self.settings.llm_model,
            system=system,
            content=[{"type": "text", "text": user}],
            max_tokens=max_tokens,
            schema=schema,
        )

    def describe_image(self, system: str, user: str, image_bytes: bytes, media_type: str,
                       *, max_tokens: int = 8192,
                       schema: dict[str, Any] | None = None) -> LLMResponse:
        import base64

        return self._send(
            model=self.settings.llm_vision_model,
            system=system,
            content=[
                {"type": "image", "source": {
                    "type": "base64", "media_type": media_type,
                    "data": base64.standard_b64encode(image_bytes).decode(),
                }},
                {"type": "text", "text": user},
            ],
            max_tokens=max_tokens,
            schema=schema,
        )

    @retry(
        stop=stop_after_attempt(API_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception_type(TRANSIENT),
        reraise=True,
    )
    def _send(self, *, model: str, system: str, content: list[dict[str, Any]],
              max_tokens: int, schema: dict[str, Any] | None) -> LLMResponse:
        output_config: dict[str, Any] = {"effort": DEFAULT_EFFORT}
        if schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": schema}

        message = self._client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config=output_config,
        )
        text = "".join(block.text for block in message.content if block.type == "text")
        return LLMResponse(
            text=text,
            tokens_in=message.usage.input_tokens,
            tokens_out=message.usage.output_tokens,
            model=message.model,
        )


class CachingClient:
    """Wraps any client and remembers replies on disk. Dev only (LLM_CACHE=1).

    The key covers the model, the prompt and the image bytes, so changing any
    of them is a miss rather than a stale hit.
    """

    def __init__(self, inner: LLMClient, directory: Path) -> None:
        self.inner = inner
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def complete(self, system: str, user: str, *, max_tokens: int = 8192,
                 schema: dict[str, Any] | None = None) -> LLMResponse:
        key = self._key("complete", system, user, schema, b"")
        return self._lookup(key) or self._store(
            key, self.inner.complete(system, user, max_tokens=max_tokens, schema=schema))

    def describe_image(self, system: str, user: str, image_bytes: bytes, media_type: str,
                       *, max_tokens: int = 8192,
                       schema: dict[str, Any] | None = None) -> LLMResponse:
        key = self._key("image", system, user, schema, image_bytes)
        return self._lookup(key) or self._store(
            key, self.inner.describe_image(system, user, image_bytes, media_type,
                                           max_tokens=max_tokens, schema=schema))

    def _key(self, kind: str, system: str, user: str,
             schema: dict[str, Any] | None, blob: bytes) -> str:
        digest = hashlib.sha256()
        model = getattr(getattr(self.inner, "settings", None), "llm_model", "")
        for part in (kind, model, system, user, json.dumps(schema, sort_keys=True)):
            digest.update(part.encode())
            digest.update(b"\x00")
        digest.update(blob)
        return digest.hexdigest()

    def _lookup(self, key: str) -> LLMResponse | None:
        path = self.directory / f"{key}.json"
        if not path.exists():
            return None
        payload = json.loads(path.read_text())
        return LLMResponse(**{**payload, "cached": True})

    def _store(self, key: str, response: LLMResponse) -> LLMResponse:
        (self.directory / f"{key}.json").write_text(json.dumps({
            "text": response.text, "tokens_in": response.tokens_in,
            "tokens_out": response.tokens_out, "model": response.model,
        }))
        return response


@dataclass
class FakeLLMClient:
    """Canned replies for tests. Pops from `replies`, records every call."""

    replies: list[LLMResponse] = field(default_factory=list)
    calls: list[dict[str, object]] = field(default_factory=list)

    def complete(self, system: str, user: str, *, max_tokens: int = 8192,
                 schema: dict[str, Any] | None = None) -> LLMResponse:
        self.calls.append({"kind": "complete", "system": system, "user": user})
        return self._next()

    def describe_image(self, system: str, user: str, image_bytes: bytes, media_type: str,
                       *, max_tokens: int = 8192,
                       schema: dict[str, Any] | None = None) -> LLMResponse:
        self.calls.append({"kind": "describe_image", "system": system, "user": user,
                           "media_type": media_type})
        return self._next()

    def _next(self) -> LLMResponse:
        if not self.replies:
            return LLMResponse(text="")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):  # pragma: no cover - defensive
            raise reply
        return reply


class RaisingLLMClient:
    """Raises a canned sequence of errors, for testing the retry path."""

    def __init__(self, errors: list[Exception], then: LLMResponse | None = None) -> None:
        self.errors = list(errors)
        self.then = then
        self.calls = 0

    def complete(self, system: str, user: str, *, max_tokens: int = 8192,
                 schema: dict[str, Any] | None = None) -> LLMResponse:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return self.then or LLMResponse(text="")

    def describe_image(self, system: str, user: str, image_bytes: bytes, media_type: str,
                       *, max_tokens: int = 8192,
                       schema: dict[str, Any] | None = None) -> LLMResponse:
        return self.complete(system, user, max_tokens=max_tokens, schema=schema)


class OpenAICompatibleClient:
    """LLMClient for any endpoint speaking the OpenAI chat-completions format.

    Covers OpenAI, Gemini's OpenAI-compatible endpoint, Together, vLLM and the
    rest: the base URL picks the provider, the wire format is the same.

    Unlike the Anthropic path this one CAN set temperature, so extraction runs
    at 0 - which is what we wanted all along and could not have on Claude.
    """

    def __init__(self, settings: Settings) -> None:
        import openai

        self.settings = settings
        self._client = openai.OpenAI(
            api_key=settings.llm_api_key or os.getenv("OPENAI_API_KEY") or "",
            base_url=settings.llm_base_url or None,
        )

    def complete(self, system: str, user: str, *, max_tokens: int = 8192,
                 schema: dict[str, Any] | None = None) -> LLMResponse:
        return self._send(self.settings.llm_model, system,
                          [{"type": "text", "text": user}], max_tokens, schema)

    def describe_image(self, system: str, user: str, image_bytes: bytes, media_type: str,
                       *, max_tokens: int = 8192,
                       schema: dict[str, Any] | None = None) -> LLMResponse:
        import base64

        encoded = base64.standard_b64encode(image_bytes).decode()
        return self._send(self.settings.llm_vision_model, system, [
            {"type": "image_url",
             "image_url": {"url": f"data:{media_type};base64,{encoded}"}},
            {"type": "text", "text": user},
        ], max_tokens, schema)

    @retry(
        stop=stop_after_attempt(API_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception_type(OPENAI_TRANSIENT),
        reraise=True,
    )
    def _send(self, model: str, system: str, content: list[dict[str, Any]],
              max_tokens: int, schema: dict[str, Any] | None) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": model,
            "max_completion_tokens": max_tokens,
            "temperature": 0,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": content}],
        }
        if schema is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "reply", "strict": True, "schema": schema},
            }

        try:
            reply = self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            # Not every endpoint supports strict json_schema. Fall back to
            # plain JSON mode rather than losing the invoice: extract.py
            # validates the reply against the schema either way.
            if schema is None or not _schema_unsupported(exc):
                raise
            kwargs["response_format"] = {"type": "json_object"}
            reply = self._client.chat.completions.create(**kwargs)

        usage = reply.usage
        return LLMResponse(
            text=reply.choices[0].message.content or "",
            tokens_in=getattr(usage, "prompt_tokens", 0) or 0,
            tokens_out=getattr(usage, "completion_tokens", 0) or 0,
            model=reply.model or model,
        )


def _schema_unsupported(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(w in text for w in ("json_schema", "response_format", "strict",
                                   "not supported", "unsupported", "invalid_argument"))


PROVIDERS = {
    "anthropic": AnthropicClient,
    "openai": OpenAICompatibleClient,
    "gemini": OpenAICompatibleClient,
}


def get_client(settings: Settings) -> LLMClient:
    """Build the client named by LLM_PROVIDER, wrapped in the cache if asked."""
    try:
        provider = PROVIDERS[settings.llm_provider]
    except KeyError:
        known = ", ".join(sorted(PROVIDERS))
        raise ValueError(
            f"Unknown LLM_PROVIDER {settings.llm_provider!r}. Known providers: {known}."
        ) from None

    client: LLMClient = provider(settings)
    if settings.llm_cache:
        client = CachingClient(client, Path(".llm_cache"))
    return client
