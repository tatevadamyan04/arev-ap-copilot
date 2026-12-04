"""JSONL run log, flushed after every step.

One row per step per invoice: ts, run_id, invoice, step, outcome, reason,
tokens_in, tokens_out, cost_usd, duration_ms. Flushed immediately so that a
run killed halfway still leaves a readable account of what it had done.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator


def new_run_id() -> str:
    return f"{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"


class RunLog:
    """Append-only JSONL. Opened for the life of a run."""

    def __init__(self, path: Path | str, run_id: str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self._handle = self.path.open("a", encoding="utf-8")

    def write(self, *, invoice: str, step: str, outcome: str | None = None,
              reason: str | None = None, tokens_in: int = 0, tokens_out: int = 0,
              cost_usd: Decimal | float | int = 0, duration_ms: int = 0,
              **extra: Any) -> None:
        row = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            "invoice": invoice,
            "step": step,
            "outcome": outcome,
            "reason": reason,
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost_usd": float(cost_usd),
            "duration_ms": duration_ms,
        }
        row.update(extra)
        self._handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._handle.flush()
        os.fsync(self._handle.fileno())  # survive a kill, not just a crash

    @contextmanager
    def step(self, invoice: str, step: str) -> Iterator[dict[str, Any]]:
        """Time a step and log it however it ends.

        The caller fills in the yielded dict; the row is written on the way
        out, including when the body raised, so a failure is never unlogged.
        """
        started = time.perf_counter()
        fields: dict[str, Any] = {}
        try:
            yield fields
        except Exception as exc:
            self.write(invoice=invoice, step=step, outcome="ERROR",
                       reason=f"{type(exc).__name__}: {exc}",
                       duration_ms=int((time.perf_counter() - started) * 1000),
                       **{k: v for k, v in fields.items() if k not in ("outcome", "reason")})
            raise
        else:
            self.write(invoice=invoice, step=step,
                       duration_ms=int((time.perf_counter() - started) * 1000), **fields)

    def close(self) -> None:
        self._handle.close()


def write_atomic(path: Path | str, text: str) -> None:
    """Write a whole file or leave the old one untouched.

    Outputs are written to a temporary file in the same directory and renamed.
    os.replace is atomic within a filesystem, so a reader never sees a
    half-written outcomes.json and a crash cannot truncate the previous run's.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
