"""The one place that talks to an LLM provider.

The rest of the code depends only on the LLMClient protocol, so swapping
provider means adding a class here and changing LLM_PROVIDER in .env.
Tests use FakeLLMClient and need no API key.

The LLM is used only to: transcribe images into numbered lines, extract fields
into a schema, choose among given PO line IDs, phrase supplier queries, and
turn founder comments into structured rules. It never decides an outcome.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from arev_ap.config import Settings


@dataclass(frozen=True)
class LLMResponse:
    """One model reply, with the usage needed for the run log."""

    text: str
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""


@runtime_checkable
class LLMClient(Protocol):
    """Everything the pipeline is allowed to ask a model to do."""

    def complete(self, system: str, user: str, *, max_tokens: int = 4096) -> LLMResponse:
        """Answer a text prompt."""
        ...

    def describe_image(
        self, system: str, user: str, image_bytes: bytes, media_type: str, *, max_tokens: int = 4096
    ) -> LLMResponse:
        """Answer a prompt about one image (used to transcribe scans and photos)."""
        ...


class AnthropicClient:
    """LLMClient backed by the Anthropic Messages API."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def complete(self, system: str, user: str, *, max_tokens: int = 4096) -> LLMResponse:
        raise NotImplementedError

    def describe_image(
        self, system: str, user: str, image_bytes: bytes, media_type: str, *, max_tokens: int = 4096
    ) -> LLMResponse:
        raise NotImplementedError


@dataclass
class FakeLLMClient:
    """Canned replies for tests. Pops from `replies`, records every call."""

    replies: list[LLMResponse] = field(default_factory=list)
    calls: list[dict[str, object]] = field(default_factory=list)

    def complete(self, system: str, user: str, *, max_tokens: int = 4096) -> LLMResponse:
        self.calls.append({"kind": "complete", "system": system, "user": user})
        return self._next()

    def describe_image(
        self, system: str, user: str, image_bytes: bytes, media_type: str, *, max_tokens: int = 4096
    ) -> LLMResponse:
        self.calls.append({"kind": "describe_image", "system": system, "user": user})
        return self._next()

    def _next(self) -> LLMResponse:
        if not self.replies:
            return LLMResponse(text="")
        return self.replies.pop(0)


PROVIDERS = {"anthropic": AnthropicClient}


def get_client(settings: Settings) -> LLMClient:
    """Build the client named by LLM_PROVIDER."""
    try:
        provider = PROVIDERS[settings.llm_provider]
    except KeyError:
        known = ", ".join(sorted(PROVIDERS))
        raise ValueError(
            f"Unknown LLM_PROVIDER {settings.llm_provider!r}. Known providers: {known}."
        ) from None
    return provider(settings)
