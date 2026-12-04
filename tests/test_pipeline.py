"""The whole `run --input <folder>` command, offline.

A fake model stands in for the real one, so these tests cost nothing and need
no API key.
"""

from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path

import pytest

from arev_ap.config import Settings
from arev_ap.llm import LLMResponse
from arev_ap.pipeline import run
from arev_ap.state import Store

ROOT = Path(__file__).resolve().parents[1]
INVOICES = ROOT / "data" / "part2" / "invoices"
REFERENCE = ROOT / "data" / "part2"

pytestmark = pytest.mark.skipif(not INVOICES.is_dir(), reason="dev invoices not present")

SETTINGS = Settings(
    llm_provider="fake", llm_api_key="", llm_model="m", llm_vision_model="mv",
    price_in_per_mtok=Decimal("5"), price_out_per_mtok=Decimal("25"),
    data_dir=ROOT / "data", out_dir=Path("out"), llm_cache=False,
)

# A readable reply: enough to resolve the supplier, but no order and no
# confirmation, so the invoice lands on NEEDS_REVIEW rather than REJECT.
WIRE_NULLS = {
    "supplier_name": {"value": "«Մաքուր Տուն» ՍՊԸ", "page": 1, "line": 1},
    "supplier_tin": {"value": "00845123", "page": 1, "line": 1},
    "invoice_number": None,
    "invoice_date": None, "branch": None, "service_period_start": None,
    "service_period_end": None, "po_or_contract": None, "currency": None,
    "bank_account": None, "net_amount": None, "vat_amount": None,
    "total_amount": None, "lines": [], "language": "en",
    "suspicious_instructions": [],
}


class ReadableClient:
    """Answers every call with a well-formed reply. Counts what it was asked."""

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, system, user, *, max_tokens=8192, schema=None) -> LLMResponse:
        self.calls += 1
        if "po_line_id" in json.dumps(schema or {}):
            return LLMResponse(text=json.dumps({"po_line_id": None}), tokens_in=10, tokens_out=5)
        if "body" in json.dumps(schema or {}):
            return LLMResponse(text=json.dumps({"body": "Dear supplier, please clarify."}),
                               tokens_in=10, tokens_out=5)
        return LLMResponse(text=json.dumps(WIRE_NULLS), tokens_in=100, tokens_out=50, model="m")

    def describe_image(self, system, user, image_bytes, media_type, *, max_tokens=8192,
                       schema=None) -> LLMResponse:
        self.calls += 1
        return LLMResponse(text=json.dumps({"lines": ["Invoice", "Total 1000 AMD"]}),
                           tokens_in=900, tokens_out=40, model="mv")


class AlwaysFailsClient:
    """Every call raises, as a dead API would."""

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, *args, **kwargs) -> LLMResponse:
        self.calls += 1
        raise ConnectionError("the model is unreachable")

    def describe_image(self, *args, **kwargs) -> LLMResponse:
        return self.complete()


class DiesPartwayClient(ReadableClient):
    """Works for a while, then the process is killed."""

    def __init__(self, die_after: int) -> None:
        super().__init__()
        self.die_after = die_after

    def complete(self, system, user, *, max_tokens=8192, schema=None) -> LLMResponse:
        if self.calls >= self.die_after:
            raise KeyboardInterrupt("simulated kill")  # not caught per invoice
        return super().complete(system, user, max_tokens=max_tokens, schema=schema)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A small folder of real invoices: one text PDF, one email, one scan."""
    target = tmp_path / "in"
    target.mkdir()
    for name in ("MT-2026-1101.pdf", "email_2026-12-04_vahan.eml", "ChistoPro_77.pdf",
                 "PaperPlus_PP-5521.pdf"):
        shutil.copy(INVOICES / name, target / name)
    return target


def _run(folder: Path, out: Path, client):
    return run(folder, out, SETTINGS, client=client, data_dir=REFERENCE)


# ------------------------------------------------- one outcome per file
def test_every_input_file_gets_exactly_one_outcome(folder: Path, tmp_path: Path) -> None:
    report = _run(folder, tmp_path / "out", ReadableClient())
    assert report.input_files == 4
    assert len(report.outcomes) == 4
    assert len({o.source_file for o in report.outcomes}) == 4


def test_outputs_are_written(folder: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    report = _run(folder, out, ReadableClient())

    assert (out / "outcomes.json").exists()
    assert (out / "outcomes.csv").exists()
    assert (out / "queue.json").exists()
    assert (out / "log.jsonl").exists()

    payload = json.loads((out / "outcomes.json").read_text())
    assert payload["input_files"] == 4 and len(payload["outcomes"]) == 4
    queue = json.loads((out / "queue.json").read_text())
    assert len(queue["items"]) == 4           # the founder sees every invoice
    assert all(item["status"] == "awaiting_founder" for item in queue["items"])

    csv_lines = (out / "outcomes.csv").read_text().strip().splitlines()
    assert len(csv_lines) == 5                # header plus one row per file


def test_log_is_valid_jsonl_with_the_required_fields(folder: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    _run(folder, out, ReadableClient())
    rows = [json.loads(line) for line in (out / "log.jsonl").read_text().splitlines()]
    assert rows
    required = {"ts", "run_id", "invoice", "step", "outcome", "reason",
                "tokens_in", "tokens_out", "cost_usd", "duration_ms"}
    assert all(required <= set(row) for row in rows)
    assert {"ingest", "extract", "match", "rules"} <= {row["step"] for row in rows}


def test_cost_comes_from_the_env_prices(folder: Path, tmp_path: Path) -> None:
    report = _run(folder, tmp_path / "out", ReadableClient())
    assert report.usage.tokens_in > 0
    # 5 USD per Mtok in, 25 out, as set in SETTINGS.
    expected = (Decimal(report.usage.tokens_in) / 1_000_000 * Decimal("5")
                + Decimal(report.usage.tokens_out) / 1_000_000 * Decimal("25"))
    assert abs(Decimal(str(report.usage.cost_usd)) - expected) < Decimal("0.000001")


# --------------------------------------------------------- run it twice
def test_second_run_processes_nothing(folder: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    first = _run(folder, out, ReadableClient())
    assert first.processed == 4 and first.skipped == 0

    client = ReadableClient()
    second = run(folder, out, SETTINGS, client=client, data_dir=REFERENCE)

    assert second.processed == 0
    assert second.skipped == 4
    assert client.calls == 0                       # the model was not asked again
    assert len(second.outcomes) == 4               # but all four are still reported
    assert [o.outcome for o in second.outcomes] == [o.outcome for o in first.outcomes]


def test_a_new_file_in_a_seen_folder_is_still_processed(folder: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    _run(folder, out, ReadableClient())
    shutil.copy(INVOICES / "CTS-00871.pdf", folder / "CTS-00871.pdf")

    second = _run(folder, out, ReadableClient())
    assert second.input_files == 5
    assert second.processed == 1 and second.skipped == 4


# ------------------------------------------------------- crash and resume
def test_a_killed_run_resumes_where_it_stopped(folder: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"

    with pytest.raises(KeyboardInterrupt):
        _run(folder, out, DiesPartwayClient(die_after=2))

    store = Store(out / "state.sqlite3")
    finished_before = sum(1 for p in folder.iterdir()
                          if store.finished_result(_sha(p)) is not None)
    store.close()
    assert finished_before < 4                     # the kill really did interrupt it

    resumed = _run(folder, out, ReadableClient())
    assert resumed.input_files == 4
    assert len(resumed.outcomes) == 4              # nothing lost by the crash
    assert resumed.skipped == finished_before
    assert resumed.processed == 4 - finished_before


def test_stage_progress_is_recorded(folder: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    _run(folder, out, ReadableClient())
    store = Store(out / "state.sqlite3")
    stages = store.stages_of(_sha(folder / "MT-2026-1101.pdf"))
    store.close()
    assert stages.get("ingest") == "done"
    assert stages.get("extract") == "done"
    assert stages.get("rules") == "done"


# ------------------------------------------------- a model that never works
def test_dead_model_gives_every_invoice_needs_review_and_skips_none(
        folder: Path, tmp_path: Path) -> None:
    client = AlwaysFailsClient()
    report = _run(folder, tmp_path / "out", client)

    assert len(report.outcomes) == 4
    assert all(o.outcome == "NEEDS_REVIEW" for o in report.outcomes)
    assert all("EXTRACTION_FAILED" in o.codes for o in report.outcomes)
    assert client.calls > 0                        # it really did try
    assert all(o.findings[0]["evidence"] for o in report.outcomes)   # the error is evidence


def test_no_client_at_all_still_produces_an_outcome_each(folder: Path, tmp_path: Path) -> None:
    report = run(folder, tmp_path / "out", SETTINGS, client=None, data_dir=REFERENCE)
    assert len(report.outcomes) == 4
    assert all(o.outcome == "NEEDS_REVIEW" for o in report.outcomes)


def test_one_bad_file_does_not_stop_the_batch(folder: Path, tmp_path: Path) -> None:
    (folder / "not_a_document.bin").write_bytes(b"\x00\x01\x02 rubbish")
    report = _run(folder, tmp_path / "out", ReadableClient())

    assert report.input_files == 5 and len(report.outcomes) == 5
    broken = next(o for o in report.outcomes if o.source_file == "not_a_document.bin")
    assert broken.outcome == "NEEDS_REVIEW" and "EXTRACTION_FAILED" in broken.codes
    assert len([o for o in report.outcomes if "EXTRACTION_FAILED" not in o.codes]) == 4


# ----------------------------------------------------------------- drafts
def test_a_query_is_drafted_for_every_invoice_needing_review(
        folder: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    report = _run(folder, out, ReadableClient())
    needing = [o for o in report.outcomes if o.outcome == "NEEDS_REVIEW"]
    assert needing
    for item in needing:
        assert item.draft and Path(item.draft).exists()
        assert "never sent" in Path(item.draft).read_text()


def test_bank_mismatch_uses_the_fixed_template_not_the_model() -> None:
    """policy.md 8.2 wording must not be left to a model to rephrase."""
    import pandas as pd

    from arev_ap.drafts import draft_query
    from arev_ap.models import Decision, Field, Finding, Invoice, Outcome

    vendors = pd.read_csv(REFERENCE / "vendors.csv", dtype=str).fillna("")
    row = vendors[vendors.vendor_id == "V001"].iloc[0]
    invoice = Invoice(source_file="x.pdf", sha256="a" * 64,
                      bank_account=Field[str](value="9999888877776666",
                                              raw_text="9999888877776666", page=1, line=9))
    decision = Decision(outcome=Outcome.NEEDS_REVIEW,
                        findings=[Finding(code="BANK_ACCOUNT_MISMATCH", message="m")])

    never_called = AlwaysFailsClient()
    text = draft_query(invoice, decision, row, client=never_called)

    assert never_called.calls == 0                  # no model involved at all
    assert row["phone"] in text                     # the number already on file
    assert row["bank_account"] in text
    assert "9999888877776666" in text
    # V001's invoice_language is hy, so the fixed template is the Armenian one.
    assert row["invoice_language"] == "hy"
    assert "հեռախոսով" in text          # "by telephone"
    assert "Dear" not in text           # and not the English fallback


def _sha(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --------------------------------------------------- founder rules in a run
def test_a_stored_rule_is_applied_on_the_next_run(folder: Path, tmp_path: Path) -> None:
    """The waived finding stays visible and a rule_applied step is logged."""
    from arev_ap.founder_rules import FounderRule, save_rules

    wire = dict(WIRE_NULLS)
    wire["supplier_name"] = {"value": "CoolTech Service LLC", "page": 1, "line": 1}
    wire["supplier_tin"] = {"value": "02234567", "page": 1, "line": 1}
    wire["total_amount"] = {"value": "98400", "page": 1, "line": 1}
    wire["currency"] = {"value": "AMD", "page": 1, "line": 1}
    wire["lines"] = [{"description": {"value": "Call-out fee", "page": 1, "line": 12},
                      "item_code": None, "quantity": None, "unit": None,
                      "unit_price": None, "line_total": None}]

    class CoolTech(ReadableClient):
        def complete(self, system, user, *, max_tokens=8192, schema=None) -> LLMResponse:
            self.calls += 1
            blob = json.dumps(schema or {})
            if "po_line_id" in blob:
                return LLMResponse(text=json.dumps({"po_line_id": None}))
            if "body" in blob:
                return LLMResponse(text=json.dumps({"body": "please clarify"}))
            return LLMResponse(text=json.dumps(wire), tokens_in=100, tokens_out=50)

    one = tmp_path / "in-one"
    one.mkdir()
    shutil.copy(INVOICES / "CTS-00879.pdf", one / "CTS-00879.pdf")
    out = tmp_path / "out"

    before = run(one, out, SETTINGS, client=CoolTech(), data_dir=REFERENCE)
    assert "CALLOUT_FEE_SEPARATE_LINE" in before.outcomes[0].codes

    save_rules(out / "founder_rules.json", [FounderRule(
        id="R-001", vendor_id="V003", waives="CALLOUT_FEE_SEPARATE_LINE",
        applies_when="emergency_repair",
        source_comment="CoolTech bills the call-out fee as a separate line; "
                       "that is fine for emergency repairs",
        source_invoice="CTS-00879.pdf", created_at="2026-12-04T00:00:00Z")])
    (out / "state.sqlite3").unlink()        # a new batch, same invoice shape

    after = run(one, out, SETTINGS, client=CoolTech(), data_dir=REFERENCE)
    item = after.outcomes[0]

    waived = next(f for f in item.findings if f["code"] == "CALLOUT_FEE_SEPARATE_LINE")
    assert "waived by R-001" in waived["message"]       # still visible
    assert any("founder_rules.json [R-001]" in e for e in waived["evidence"])

    log = [json.loads(line) for line in (out / "log.jsonl").read_text().splitlines()]
    applied = [r for r in log if r["step"] == "rule_applied"]
    assert applied and applied[-1]["rule_id"] == "R-001"
    assert applied[-1]["reason"] == "CALLOUT_FEE_SEPARATE_LINE"
