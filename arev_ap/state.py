"""What the system remembers between invoices and between runs.

Two things live in one SQLite file:

  processed   every file we have finished, keyed by the SHA-256 of its bytes,
              so the same folder twice does not process an invoice twice and a
              run that stops halfway resumes where it left off.

  history     one row per invoice we have accepted into the process, so a
              duplicate can be spotted against earlier runs and not only
              against the batch in front of us.

A duplicate is not a property of a file; it is a property of what the invoice
claims. So history stores the identity (supplier, invoice number, total, order,
period) as well as the content hash.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed (
    content_sha256 TEXT PRIMARY KEY,
    source_file    TEXT NOT NULL,
    run_id         TEXT NOT NULL,
    outcome        TEXT,
    decision_json  TEXT,
    finished_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stages (
    content_sha256 TEXT NOT NULL,
    stage          TEXT NOT NULL,
    status         TEXT NOT NULL,
    detail         TEXT,
    run_id         TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (content_sha256, stage)
);
CREATE TABLE IF NOT EXISTS history (
    content_sha256 TEXT PRIMARY KEY,
    source_file    TEXT NOT NULL,
    run_id         TEXT NOT NULL,
    vendor_id      TEXT,
    invoice_number TEXT,
    number_key     TEXT,
    branch_id      TEXT,
    po_number      TEXT,
    total_amount   TEXT,
    period_key     TEXT,
    invoice_date   TEXT,
    is_reminder    INTEGER NOT NULL DEFAULT 0,
    seen_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_number ON history (vendor_id, number_key);
CREATE INDEX IF NOT EXISTS history_period ON history (vendor_id, branch_id, period_key);
CREATE INDEX IF NOT EXISTS history_amount ON history (vendor_id, po_number, total_amount);
"""


def number_key(invoice_number: str | None) -> str:
    """Invoice numbers compared ignoring punctuation: VS/26/1187 == VS-26-1187."""
    return re.sub(r"[^0-9a-z]", "", (invoice_number or "").casefold())


def period_key(start: date | None, end: date | None, fallback: date | None) -> str:
    """The calendar month a monthly contract invoice bills for."""
    chosen = start or end or fallback
    return f"{chosen:%Y-%m}" if chosen else ""


@dataclass(frozen=True)
class HistoryRow:
    """One invoice as the system has previously seen it."""

    content_sha256: str
    source_file: str
    run_id: str
    vendor_id: str | None
    invoice_number: str | None
    number_key: str
    branch_id: str | None
    po_number: str | None
    total_amount: str | None
    period_key: str
    invoice_date: str | None
    is_reminder: bool

    def describe(self) -> str:
        where = self.invoice_date or "date unknown"
        return f"{self.source_file} ({self.invoice_number or 'no number'}, {where})"


class Store:
    """The run's memory. Safe to open repeatedly; the schema is created once."""

    def __init__(self, path: Path | str = "out/state.sqlite3") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.row_factory = sqlite3.Row
        with closing(self.connection.cursor()) as cursor:
            cursor.executescript(SCHEMA)
        self.connection.commit()

    # ------------------------------------------------------------ resuming
    def already_processed(self, content_sha256: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM processed WHERE content_sha256 = ?", (content_sha256,)
        ).fetchone()
        return row is not None

    def mark_processed(self, content_sha256: str, source_file: str, run_id: str,
                       outcome: str, decision_json: str | None = None) -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO processed VALUES (?, ?, ?, ?, ?, ?)",
            (content_sha256, source_file, run_id, outcome, decision_json, _now()),
        )
        self.connection.commit()

    def finished_result(self, content_sha256: str) -> dict[str, object] | None:
        """The stored outcome of an invoice finished by this or an earlier run.

        A resumed run must still report every input file, including the ones it
        skips, so the decision is kept, not just the fact that it happened.
        """
        row = self.connection.execute(
            "SELECT source_file, run_id, outcome, decision_json FROM processed "
            "WHERE content_sha256 = ?", (content_sha256,)).fetchone()
        if row is None:
            return None
        return {"source_file": row["source_file"], "run_id": row["run_id"],
                "outcome": row["outcome"], "decision_json": row["decision_json"]}

    # -------------------------------------------------------------- stages
    def stage_status(self, content_sha256: str, stage: str) -> str | None:
        row = self.connection.execute(
            "SELECT status FROM stages WHERE content_sha256 = ? AND stage = ?",
            (content_sha256, stage)).fetchone()
        return row["status"] if row else None

    def mark_stage(self, content_sha256: str, stage: str, status: str, run_id: str,
                   detail: str | None = None) -> None:
        """Record how far an invoice got, so a killed run can pick it up again."""
        self.connection.execute(
            "INSERT OR REPLACE INTO stages VALUES (?, ?, ?, ?, ?, ?)",
            (content_sha256, stage, status, detail, run_id, _now()),
        )
        self.connection.commit()

    def stages_of(self, content_sha256: str) -> dict[str, str]:
        return {r["stage"]: r["status"] for r in self.connection.execute(
            "SELECT stage, status FROM stages WHERE content_sha256 = ?", (content_sha256,))}

    # ----------------------------------------------------------- duplicates
    def remember(self, row: HistoryRow) -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO history VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (row.content_sha256, row.source_file, row.run_id, row.vendor_id,
             row.invoice_number, row.number_key, row.branch_id, row.po_number,
             row.total_amount, row.period_key, row.invoice_date, int(row.is_reminder), _now()),
        )
        self.connection.commit()

    def same_invoice_number(self, vendor_id: str | None, key: str,
                            exclude_sha: str) -> list[HistoryRow]:
        """Policy 9.1, first half: same supplier, same invoice number."""
        if not vendor_id or not key:
            return []
        return self._rows(
            "SELECT * FROM history WHERE vendor_id = ? AND number_key = ? "
            "AND content_sha256 != ?", (vendor_id, key, exclude_sha))

    def same_order_and_amount(self, vendor_id: str | None, po_number: str | None,
                              total: Decimal | None, exclude_sha: str) -> list[HistoryRow]:
        """Policy 9.1, second half: a re-issued invoice under a different number."""
        if not vendor_id or not po_number or total is None:
            return []
        return self._rows(
            "SELECT * FROM history WHERE vendor_id = ? AND po_number = ? "
            "AND total_amount = ? AND content_sha256 != ?",
            (vendor_id, po_number, str(total), exclude_sha))

    def same_period(self, vendor_id: str | None, branch_id: str | None, key: str,
                    exclude_sha: str) -> list[HistoryRow]:
        """Policy 6.3: this branch already has an invoice for this month."""
        if not vendor_id or not branch_id or not key:
            return []
        return self._rows(
            "SELECT * FROM history WHERE vendor_id = ? AND branch_id = ? AND period_key = ? "
            "AND content_sha256 != ?", (vendor_id, branch_id, key, exclude_sha))

    def _rows(self, sql: str, args: tuple[object, ...]) -> list[HistoryRow]:
        return [
            HistoryRow(
                content_sha256=r["content_sha256"], source_file=r["source_file"],
                run_id=r["run_id"], vendor_id=r["vendor_id"],
                invoice_number=r["invoice_number"], number_key=r["number_key"],
                branch_id=r["branch_id"], po_number=r["po_number"],
                total_amount=r["total_amount"], period_key=r["period_key"],
                invoice_date=r["invoice_date"], is_reminder=bool(r["is_reminder"]),
            )
            for r in self.connection.execute(sql, args).fetchall()
        ]

    def close(self) -> None:
        self.connection.close()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
