"""Settings and column mappings.

Every setting comes from the environment (.env, never committed). Every CSV
column name the pipeline reads lives in COLUMNS so the real company files can
be adapted by editing one place.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    """Runtime settings, read once at startup."""

    llm_provider: str
    llm_api_key: str
    llm_model: str
    llm_vision_model: str
    price_in_per_mtok: Decimal
    price_out_per_mtok: Decimal
    data_dir: Path
    out_dir: Path
    llm_cache: bool
    #: Set for any OpenAI-compatible endpoint (Gemini, Together, vLLM, OpenAI).
    #: Optional and last so existing callers keep working.
    llm_base_url: str | None = None


def load_settings() -> Settings:
    """Read settings from .env plus the real environment."""
    load_dotenv()
    base_url = os.getenv("LLM_BASE_URL", "").strip() or None
    # An OpenAI-compatible endpoint is identified by its base URL. Gemini,
    # Together, vLLM and OpenAI itself all speak the same wire format, so one
    # client covers them; the base URL is what picks the provider.
    default_provider = "openai" if base_url else "anthropic"
    return Settings(
        llm_provider=os.getenv("LLM_PROVIDER", default_provider),
        llm_api_key=os.getenv("LLM_API_KEY", ""),
        llm_model=os.getenv("LLM_MODEL", "claude-opus-5"),
        llm_vision_model=os.getenv("LLM_VISION_MODEL", "claude-opus-5"),
        price_in_per_mtok=Decimal(os.getenv("PRICE_IN_PER_MTOK", "0")),
        price_out_per_mtok=Decimal(os.getenv("PRICE_OUT_PER_MTOK", "0")),
        data_dir=Path(os.getenv("DATA_DIR", "data")),
        out_dir=Path(os.getenv("OUT_DIR", "out")),
        llm_cache=os.getenv("LLM_CACHE", "0") == "1",
        llm_base_url=base_url,
    )


# Column names in the reference data files.
#
# Key   = the name the code uses.
# Value = the header as it appears in the CSV today.
#
# The real company files may spell these differently. Change the values here;
# never reach for a raw header anywhere else in the package.
COLUMNS: dict[str, dict[str, str]] = {
    "purchase_orders": {
        "po_number": "po_number",
        "type": "type",  # CONTRACT or PO
        "vendor_id": "vendor_id",
        "branch_id": "branch_id",
        "item_code": "item_code",
        "description": "description",
        "quantity": "quantity",
        "unit": "unit",
        "agreed_unit_price": "agreed_unit_price",
        "currency": "currency",
        "valid_from": "valid_from",
        "valid_to": "valid_to",
        "status": "status",
    },
    "branch_confirmations": {
        "confirmation_id": "confirmation_id",
        "branch_id": "branch_id",
        "vendor_id": "vendor_id",
        "po_number": "po_number",
        "description": "description",
        "quantity_confirmed": "quantity_confirmed",
        "type": "type",  # work_completed or goods_received
        "confirmed_date": "confirmed_date",
        "signed_by": "signed_by",
    },
    "vendors": {
        "vendor_id": "vendor_id",
        "name": "name",
        "name_local": "name_local",  # Armenian or Russian spelling
        "category": "category",
        "tin": "tin",  # tax number: TIN / ՀՎՀՀ / ИНН
        "vat_registered": "vat_registered",
        "bank_name": "bank_name",
        "bank_account": "bank_account",
        "default_currency": "default_currency",
        "email": "email",
        "phone": "phone",
        "payment_terms_days": "payment_terms_days",
        "early_payment_discount": "early_payment_discount",
        "late_payment_penalty": "late_payment_penalty",
        "invoice_language": "invoice_language",
    },
    # Read from labels_dev.csv. labels_new.csv is assumed to have the same
    # headers; it is held out and has not been opened.
    "labels": {
        "file": "file",
        "outcome": "outcome",
        "reason_codes": "reason_codes",
        "vendor_id": "vendor_id",
        "supplier_name": "supplier_name",
        "invoice_number": "invoice_number",
        "invoice_date": "invoice_date",
        "branch_id": "branch_id",
        "service_period_start": "service_period_start",
        "service_period_end": "service_period_end",
        "po_or_contract": "po_or_contract",
        "currency": "currency",
        "line_count": "line_count",
        "net_amount": "net_amount",
        "vat_amount": "vat_amount",
        "total_amount": "total_amount",
        "bank_account": "bank_account",
        "language": "language",
        "format": "format",
        "note": "note",
    },
}
