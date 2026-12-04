"""The shapes everything else passes around.

Two rules hold throughout:
  - money is Decimal, never float;
  - every extracted value carries the page and line it was read from, so any
    number in a decision can be pointed at on the original document.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict
from pydantic import Field as PydanticField

T = TypeVar("T")


class Field(BaseModel, Generic[T]):
    """One extracted value and the exact spot on the document it came from.

    `raw_text` is what the document actually said; `value` is that parsed into
    a usable type. Keeping both means a normalisation bug can always be traced
    back to the original wording.
    """

    model_config = ConfigDict(frozen=True)

    value: T
    raw_text: str
    page: int = PydanticField(ge=1)
    line: int = PydanticField(ge=1)
    confidence: float = PydanticField(default=1.0, ge=0.0, le=1.0)

    def where(self) -> str:
        """Human-readable provenance, for evidence strings."""
        return f"page {self.page}, line {self.line}"


class Line(BaseModel):
    """One billed line on the invoice."""

    description: Field[str]
    quantity: Field[Decimal] | None = None
    unit: Field[str] | None = None
    unit_price: Field[Decimal] | None = None
    line_total: Field[Decimal] | None = None
    item_code: Field[str] | None = None


class Invoice(BaseModel):
    """Everything we read off one invoice. Every field may be missing.

    A field being None means we could not find it, which is itself a finding
    for rules.py - it is never silently treated as zero or empty.
    """

    source_file: str
    sha256: str

    supplier_name: Field[str] | None = None
    supplier_tin: Field[str] | None = None
    invoice_number: Field[str] | None = None
    invoice_date: Field[date] | None = None
    branch: Field[str] | None = None
    service_period_start: Field[date] | None = None
    service_period_end: Field[date] | None = None
    po_or_contract: Field[str] | None = None

    lines: list[Line] = PydanticField(default_factory=list)

    net_amount: Field[Decimal] | None = None
    vat_amount: Field[Decimal] | None = None
    total_amount: Field[Decimal] | None = None
    currency: Field[str] | None = None
    bank_account: Field[str] | None = None

    language: str | None = None


class Finding(BaseModel):
    """One thing a rule noticed. Findings never decide; they only report.

    `evidence` holds quoted document text with its page and line, so the
    founder can check the claim without opening the invoice.
    """

    model_config = ConfigDict(frozen=True)

    code: str
    message: str
    evidence: list[str] = PydanticField(default_factory=list)


class Outcome(StrEnum):
    READY_TO_APPROVE = "READY_TO_APPROVE"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    REJECT = "REJECT"


class Decision(BaseModel):
    """What the founder is shown. Produced by rules.py and nothing else."""

    outcome: Outcome
    findings: list[Finding] = PydanticField(default_factory=list)
    waived_by: list[str] = PydanticField(default_factory=list)
    """Ids of the founder rules that waived a finding, so every application is visible."""
