"""Runs the steps in order for one folder of invoices.

ingest -> transcribe -> extract -> normalize -> match -> policy rules ->
founder rules -> decide -> draft -> queue.

Two guarantees shape the code:

  Nothing is skipped silently. Every input file produces exactly one outcome.
  Any failure - unreadable file, model error, a bug in a rule - is caught per
  invoice and becomes NEEDS_REVIEW + EXTRACTION_FAILED with the error as
  evidence. The run asserts outcomes == input files before it finishes.

  The same folder twice processes nothing twice. Progress is recorded per
  invoice and per stage against the SHA-256 of the file's bytes, so a run that
  is killed resumes, and a finished invoice is reported from store, not redone.

Extraction happens for the whole batch before any rule runs, because policy.md
9.1 decides which of two duplicates is the original by invoice date, and the
date is not known until the invoice has been read.
"""

from __future__ import annotations

import json
import traceback
from dataclasses import dataclass, field as dataclass_field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from arev_ap.config import Settings
from arev_ap.drafts import draft_query, save_draft
from arev_ap.extract import Extraction, ExtractionFailed, Usage, extract
from arev_ap.founder_rules import apply_rules, load_rules
from arev_ap.ingest import Document, ingest_folder
from arev_ap.llm import LLMClient
from arev_ap.logging_ import RunLog, new_run_id, write_atomic
from arev_ap.match import Match, Matched, Reference, col, match_invoice
from arev_ap.models import Decision, Finding, Invoice, Outcome
from arev_ap.normalize import to_invoice
from arev_ap.rules import (Context, decide, history_row, is_emergency, monthly_contract_row,
                           processing_order, run_rules)
from arev_ap.state import Store

STAGES = ("ingest", "extract", "match", "rules", "draft")


@dataclass
class InvoiceOutcome:
    source_file: str
    sha256: str
    outcome: str
    codes: list[str]
    findings: list[dict[str, Any]]
    draft: str | None = None
    vendor_id: str | None = None
    branch_id: str | None = None
    po_number: str | None = None
    supplier_name: str | None = None
    category: str | None = None
    bank_account: str | None = None
    invoice_number: str | None = None
    invoice_date: str | None = None
    total_amount: str | None = None
    currency: str | None = None
    low_confidence: list[str] = dataclass_field(default_factory=list)
    skipped: bool = False
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0


@dataclass
class RunReport:
    run_id: str
    input_files: int
    outcomes: list[InvoiceOutcome]
    processed: int
    skipped: int
    usage: Usage

    def counts(self) -> dict[str, int]:
        tally: dict[str, int] = {}
        for item in self.outcomes:
            tally[item.outcome] = tally.get(item.outcome, 0) + 1
        return tally


def _failed_outcome(doc: Document, why: str) -> tuple[Decision, InvoiceOutcome]:
    finding = Finding(code="EXTRACTION_FAILED",
                      message="The system could not process this invoice, so it has not "
                              "been checked. It needs a human.",
                      evidence=[f"{Path(doc.path).name}: {why}"])
    # Through decide() like every other outcome, so rules.py stays the single
    # place a Decision is made. EXTRACTION_FAILED is not a REJECT code, so this
    # comes back NEEDS_REVIEW - but the mapping lives in one function, not two.
    decision = decide([finding])
    return decision, InvoiceOutcome(
        source_file=Path(doc.path).name, sha256=doc.sha256,
        outcome=decision.outcome.value, codes=["EXTRACTION_FAILED"],
        findings=[finding.model_dump()])


def run(input_dir: Path | str, out_dir: Path | str, settings: Settings,
        client: LLMClient | None = None, store: Store | None = None,
        run_id: str | None = None, data_dir: Path | str | None = None) -> RunReport:
    """Process a folder of invoices. Returns one outcome per input file."""
    input_dir, out_dir = Path(input_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    run_id = run_id or new_run_id()
    store = store or Store(out_dir / "state.sqlite3")
    reference = Reference.load(data_dir or (settings.data_dir / "part2"))
    log = RunLog(out_dir / "log.jsonl", run_id)
    usage = Usage()
    founder_rules = load_rules(out_dir / "founder_rules.json")
    if founder_rules:
        log.write(invoice="-", step="founder_rules", outcome="OK",
                  reason=f"{len(founder_rules)} stored rule(s): "
                         + "; ".join(r.describe() for r in founder_rules))

    try:
        documents = ingest_folder(input_dir)
        log.write(invoice="-", step="ingest_folder", outcome="OK",
                  reason=f"{len(documents)} files in {input_dir}")

        extractions, failures, skipped = _extract_all(
            documents, client, settings, store, log, usage, run_id)

        order = processing_order([
            (_invoice_date(extractions.get(d.sha256)), Path(d.path).name) for d in documents])

        outcomes: list[InvoiceOutcome] = []
        for index in order:
            doc = documents[index]
            name = Path(doc.path).name

            if doc.sha256 in skipped:
                outcomes.append(skipped[doc.sha256])
                continue
            if doc.sha256 in failures:
                decision, item = _failed_outcome(doc, failures[doc.sha256])
                _finish(store, log, out_dir, doc, decision, item, run_id, None, None, client)
                outcomes.append(item)
                continue

            outcomes.append(_decide_one(doc, extractions[doc.sha256], reference, store, log,
                                        out_dir, settings, client, run_id, founder_rules))

        # Nothing may be skipped silently: one outcome per input file, always.
        assert len(outcomes) == len(documents), (
            f"{len(outcomes)} outcomes for {len(documents)} input files")
        assert {o.sha256 for o in outcomes} == {d.sha256 for d in documents}, \
            "outcomes do not correspond one-to-one with the input files"

        report = RunReport(run_id=run_id, input_files=len(documents), outcomes=outcomes,
                           processed=sum(1 for o in outcomes if not o.skipped),
                           skipped=sum(1 for o in outcomes if o.skipped), usage=usage)
        _write_outputs(out_dir, report)
        log.write(invoice="-", step="run", outcome="OK",
                  reason=f"{report.processed} processed, {report.skipped} already done",
                  tokens_in=usage.tokens_in, tokens_out=usage.tokens_out,
                  cost_usd=usage.cost_usd)
        return report
    finally:
        log.close()


def _invoice_date(extraction: Extraction | None) -> date | None:
    if extraction is None:
        return None
    from arev_ap.normalize import to_date
    field = extraction.fields.get("invoice_date")
    return to_date(field.value) if field else None


def _extract_all(documents: list[Document], client: LLMClient | None, settings: Settings,
                 store: Store, log: RunLog, usage: Usage, run_id: str
                 ) -> tuple[dict[str, Extraction], dict[str, str], dict[str, InvoiceOutcome]]:
    """Read every invoice first; the duplicate rules need the dates up front."""
    extractions: dict[str, Extraction] = {}
    failures: dict[str, str] = {}
    skipped: dict[str, InvoiceOutcome] = {}

    for doc in documents:
        name = Path(doc.path).name

        done = store.finished_result(doc.sha256)
        if done is not None:
            payload = json.loads(done["decision_json"] or "{}")
            skipped[doc.sha256] = InvoiceOutcome(
                source_file=name, sha256=doc.sha256, outcome=str(done["outcome"]),
                codes=payload.get("codes", []), findings=payload.get("findings", []),
                draft=payload.get("draft"), skipped=True,
                **{k: payload.get(k) for k in ("vendor_id", "branch_id", "po_number",
                                               "invoice_number", "invoice_date",
                                               "total_amount", "currency",
                                               "supplier_name", "bank_account",
                                               "category")})
            log.write(invoice=name, step="skip", outcome=str(done["outcome"]),
                      reason=f"already finished by run {done['run_id']}")
            continue

        store.mark_stage(doc.sha256, "ingest",
                         "failed" if doc.failed else "done", run_id, doc.error)
        if doc.failed:
            failures[doc.sha256] = doc.error or "unreadable file"
            log.write(invoice=name, step="ingest", outcome="ERROR", reason=doc.error)
            continue
        log.write(invoice=name, step="ingest", outcome="OK",
                  reason=f"{doc.kind.value}, {doc.pages} page(s)")

        if client is None:
            failures[doc.sha256] = "no LLM client configured, so nothing was read"
            store.mark_stage(doc.sha256, "extract", "failed", run_id, "no client")
            log.write(invoice=name, step="extract", outcome="ERROR", reason="no LLM client")
            continue

        try:
            with log.step(name, "extract") as fields:
                result = extract(doc, client, settings)
                extractions[doc.sha256] = result
                usage.tokens_in += result.usage.tokens_in
                usage.tokens_out += result.usage.tokens_out
                usage.calls += result.usage.calls
                usage.cost_usd = usage.cost_usd + result.usage.cost_usd
                fields.update(outcome="OK", tokens_in=result.usage.tokens_in,
                              tokens_out=result.usage.tokens_out,
                              cost_usd=result.usage.cost_usd,
                              reason=f"{len(result.low_confidence)} low-confidence field(s)")
            store.mark_stage(doc.sha256, "extract", "done", run_id)
        except ExtractionFailed as exc:
            failures[doc.sha256] = str(exc)
            store.mark_stage(doc.sha256, "extract", "failed", run_id, str(exc))
        except Exception as exc:  # a bug must not take the batch down
            failures[doc.sha256] = f"{type(exc).__name__}: {exc}"
            store.mark_stage(doc.sha256, "extract", "failed", run_id, traceback.format_exc())

    return extractions, failures, skipped


def _decide_one(doc: Document, extraction: Extraction, reference: Reference, store: Store,
                log: RunLog, out_dir: Path, settings: Settings, client: LLMClient | None,
                run_id: str, founder_rules=()) -> InvoiceOutcome:
    """normalize -> match -> rules -> decide -> draft, for one invoice."""
    name = Path(doc.path).name
    try:
        invoice: Invoice = to_invoice(extraction)  # type: ignore[assignment]

        with log.step(name, "match") as fields:
            matched = match_invoice(
                supplier_name=_val(invoice.supplier_name),
                supplier_tin=_val(invoice.supplier_tin),
                branch_text=_val(invoice.branch),
                quoted_po=_val(invoice.po_or_contract),
                invoice_date=_val(invoice.invoice_date),
                invoice_lines=[_line_dict(line) for line in invoice.lines],
                ref=reference, client=client)
            fields.update(outcome="OK",
                          reason=f"vendor={matched.vendor.value} branch={matched.branch.value} "
                                 f"po={matched.po.value}")
        store.mark_stage(doc.sha256, "match", "done", run_id)

        with log.step(name, "rules") as fields:
            ctx = Context(invoice=invoice, matched=matched, reference=reference,
                          text_lines=list(extraction.text_lines),
                          suspicious_instructions=list(extraction.suspicious_instructions),
                          store=store, is_reminder=_looks_like_reminder(doc, extraction),
                          run_id=run_id)
            findings = run_rules(ctx)
            fields.update(reason=", ".join(f.code for f in findings) or "all checks passed")

        # policy.md first, then anything the founder has told us since.
        active, waived, applied = apply_rules(
            list(findings), list(founder_rules),
            vendor_id=matched.vendor.value,
            category=_vendor_category(reference, matched),
            emergency=is_emergency(ctx),
            has_order=matched.po.found,
            monthly_contract=monthly_contract_row(ctx) is not None)
        for rule_id, code in applied:
            log.write(invoice=name, step="rule_applied", outcome="WAIVED", reason=code,
                      rule_id=rule_id)
        decision = decide(active, waived_by=[rule_id for rule_id, _ in applied])
        decision.findings = active + waived      # waived stays visible
        log.write(invoice=name, step="decide", outcome=decision.outcome.value,
                  reason=", ".join(f.code for f in decision.findings) or "all checks passed")
        store.mark_stage(doc.sha256, "rules", "done", run_id)
        store.remember(history_row(ctx, run_id=run_id))

        item = InvoiceOutcome(
            source_file=name, sha256=doc.sha256, outcome=decision.outcome.value,
            codes=[f.code for f in decision.findings],
            findings=[f.model_dump() for f in decision.findings],
            vendor_id=matched.vendor.value, branch_id=matched.branch.value,
            po_number=matched.po.value, supplier_name=_text(invoice.supplier_name),
            category=_vendor_category(reference, matched),
            bank_account=_text(invoice.bank_account),
            invoice_number=_text(invoice.invoice_number),
            invoice_date=_text(invoice.invoice_date), total_amount=_text(invoice.total_amount),
            currency=_text(invoice.currency), low_confidence=extraction.low_confidence,
            tokens_in=extraction.usage.tokens_in, tokens_out=extraction.usage.tokens_out,
            cost_usd=float(extraction.usage.cost_usd))

        _finish(store, log, out_dir, doc, decision, item, run_id, invoice, matched, client,
                reference)
        return item

    except Exception as exc:
        store.mark_stage(doc.sha256, "rules", "failed", run_id, traceback.format_exc())
        log.write(invoice=name, step="rules", outcome="ERROR",
                  reason=f"{type(exc).__name__}: {exc}")
        decision, item = _failed_outcome(doc, f"{type(exc).__name__}: {exc}")
        _finish(store, log, out_dir, doc, decision, item, run_id, None, None, client)
        return item


def _finish(store: Store, log: RunLog, out_dir: Path, doc: Document, decision: Decision,
            item: InvoiceOutcome, run_id: str, invoice: Invoice | None,
            matched: Matched | None, client: LLMClient | None,
            reference: Reference | None = None) -> None:
    """Draft the query if one is needed, then record the invoice as done."""
    name = Path(doc.path).name

    if decision.outcome is Outcome.NEEDS_REVIEW:
        try:
            with log.step(name, "draft") as fields:
                target = invoice or Invoice(source_file=name, sha256=doc.sha256)
                vendor_row = _vendor_row(reference, matched)
                text = draft_query(target, decision, vendor_row, client=client)
                path = save_draft(out_dir, name, text)
                item.draft = str(path)
                fields.update(outcome="OK", reason=f"saved to {path}, never sent")
            store.mark_stage(doc.sha256, "draft", "done", run_id)
        except Exception as exc:  # a failed draft must not lose the outcome
            log.write(invoice=name, step="draft", outcome="ERROR",
                      reason=f"{type(exc).__name__}: {exc}")
            store.mark_stage(doc.sha256, "draft", "failed", run_id, str(exc))

    payload = {
        "codes": item.codes, "findings": item.findings, "draft": item.draft,
        "vendor_id": item.vendor_id, "branch_id": item.branch_id, "po_number": item.po_number,
        "invoice_number": item.invoice_number, "invoice_date": item.invoice_date,
        "total_amount": item.total_amount, "currency": item.currency,
        "supplier_name": item.supplier_name, "bank_account": item.bank_account,
        "category": item.category,
    }
    store.mark_processed(doc.sha256, name, run_id, decision.outcome.value,
                         json.dumps(payload, ensure_ascii=False))


def _vendor_category(reference: Reference | None, matched: Matched | None) -> str | None:
    row = _vendor_row(reference, matched)
    return None if row is None else str(row[col("vendors", "category")])


def _vendor_row(reference: Reference | None, matched: Matched | None):
    if reference is None or matched is None or not matched.vendor.found:
        return None
    rows = reference.vendors
    hit = rows[rows[col("vendors", "vendor_id")] == matched.vendor.value]
    return hit.iloc[0] if len(hit) else None


def _looks_like_reminder(doc: Document, extraction: Extraction) -> bool:
    """policy.md 9.1: a reminder or re-sent copy is never the original."""
    name = Path(doc.path).name.lower()
    if "reminder" in name or "re-send" in name or "resend" in name:
        return True
    head = " ".join(line.text for line in extraction.text_lines[:3]).lower()
    return head.startswith("subject: re:") or "reminder" in head or "напоминание" in head


def _val(field):
    return None if field is None else field.value


def _text(field):
    return None if field is None else str(field.value)


def _line_dict(line) -> dict[str, Any]:
    return {"description": _val(line.description), "item_code": _val(line.item_code),
            "quantity": _val(line.quantity), "unit": _val(line.unit),
            "unit_price": _val(line.unit_price), "line_total": _val(line.line_total)}


def _write_outputs(out_dir: Path, report: RunReport) -> None:
    """outcomes.json, outcomes.csv and queue.json, each written atomically."""
    import csv
    import io

    rows = [
        {"file": o.source_file, "outcome": o.outcome, "reason_codes": ";".join(o.codes),
         "vendor_id": o.vendor_id or "", "branch_id": o.branch_id or "",
         "po_or_contract": o.po_number or "", "supplier_name": o.supplier_name or "",
         "bank_account": o.bank_account or "", "invoice_number": o.invoice_number or "",
         "invoice_date": o.invoice_date or "", "total_amount": o.total_amount or "",
         "currency": o.currency or "", "low_confidence": ";".join(o.low_confidence),
         "draft": o.draft or "", "sha256": o.sha256}
        for o in report.outcomes
    ]

    write_atomic(out_dir / "outcomes.json", json.dumps({
        "run_id": report.run_id,
        "input_files": report.input_files,
        "processed": report.processed,
        "skipped_already_done": report.skipped,
        "counts": report.counts(),
        "tokens_in": report.usage.tokens_in,
        "tokens_out": report.usage.tokens_out,
        "cost_usd": float(report.usage.cost_usd),
        "outcomes": [o.__dict__ for o in report.outcomes],
    }, ensure_ascii=False, indent=2, default=str))

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()) if rows else ["file"])
    writer.writeheader()
    writer.writerows(rows)
    write_atomic(out_dir / "outcomes.csv", buffer.getvalue())

    def queue_item(o: InvoiceOutcome) -> dict[str, Any]:
        """One shape for every queue row.

        This was two near-identical literals, one per outcome group, and they
        drifted: the founder rules need `category` to scope a rule to a kind of
        supplier, and only one of the two copies carried it. One builder means
        a field can only be forgotten everywhere, which is visible.
        """
        return {"file": o.source_file, "outcome": o.outcome, "reason_codes": o.codes,
                "findings": o.findings, "draft_query": o.draft,
                "supplier": o.vendor_id, "category": o.category,
                "branch": o.branch_id, "order": o.po_number,
                "invoice_number": o.invoice_number, "total": o.total_amount,
                "currency": o.currency, "low_confidence_fields": o.low_confidence,
                "status": "awaiting_founder", "comment": None}

    # Needing attention first; the one-click approvals after.
    queue = ([queue_item(o) for o in report.outcomes
              if o.outcome != Outcome.READY_TO_APPROVE.value]
             + [queue_item(o) for o in report.outcomes
                if o.outcome == Outcome.READY_TO_APPROVE.value])
    write_atomic(out_dir / "queue.json", json.dumps(
        {"run_id": report.run_id, "items": queue}, ensure_ascii=False, indent=2, default=str))
