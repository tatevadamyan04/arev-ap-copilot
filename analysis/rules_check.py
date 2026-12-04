"""Run rules.py over all 30 dev invoices and compare the outcome to the label.

Run:  python analysis/rules_check.py

WHAT THIS DOES AND DOES NOT TEST. extract.py needs an API key, so instead of
reading the invoices this feeds the rules the field values from labels_dev.csv
- supplier, branch, order, totals, VAT, currency, bank account, period - as if
extraction had been perfect. The question it answers is therefore:

    given correct field values, do the rules reach the labelled outcome?

That isolates rules.py from extraction. Two consequences, both reported below
rather than hidden:
  - labels_dev.csv has no line-level detail (no per-line price, quantity or
    description), so the four line-level codes cannot fire here at all;
  - SUSPICIOUS_CONTENT is real: the regex backstop runs over the actual
    ingested text of each file.
"""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from arev_ap.ingest import ingest_folder  # noqa: E402
from arev_ap.match import Match, Matched, Reference, match_confirmation  # noqa: E402
from arev_ap.models import Field, Invoice  # noqa: E402
from arev_ap.normalize import to_date, to_decimal  # noqa: E402
from arev_ap.rules import Context, decide, history_row, processing_order, run_rules  # noqa: E402
from arev_ap.state import Store  # noqa: E402

INVOICES = Path("data/part2/invoices")
LABELS = Path("data/part2/labels_dev.csv")
REFERENCE = Path("data/part2")

#: Codes that need per-line detail the labels do not carry.
LINE_LEVEL_CODES = {"PRICE_OVER_TOLERANCE", "UNLISTED_LINE", "QTY_EXCEEDS_RECEIVED",
                    "CALLOUT_FEE_SEPARATE_LINE"}


def fstr(value: str, line: int = 1) -> Field[str] | None:
    return Field[str](value=value, raw_text=value, page=1, line=line) if value else None


def fdec(value: str, line: int = 1) -> Field[Decimal] | None:
    parsed = to_decimal(value)
    return (Field[Decimal](value=parsed, raw_text=value, page=1, line=line)
            if parsed is not None else None)


def fdate(value: str, line: int = 1) -> Field[date] | None:
    parsed = to_date(value)
    return (Field[date](value=parsed, raw_text=value, page=1, line=line)
            if parsed is not None else None)


def hit(value: str, how: str) -> Match:
    return Match(value, how=how, score=100.0) if value else Match(None, how="label says none")


def main() -> None:
    labels = pd.read_csv(LABELS, dtype=str).fillna("").set_index("file")
    ref = Reference.load(REFERENCE)
    docs = {Path(d.path).name: d for d in ingest_folder(INVOICES)}

    state_path = Path("out/rules_check.sqlite3")
    state_path.unlink(missing_ok=True)
    store = Store(state_path)

    # policy.md 9.1: the original is the one with the earlier invoice date, so
    # the batch must be processed in a fixed order, not in directory order.
    names = [n for n in docs if n in labels.index]
    ordered = [names[i] for i in processing_order(
        [(to_date(labels.loc[n, "invoice_date"]), n) for n in names])]

    rows = []
    for name in ordered:
        want = labels.loc[name]
        doc = docs[name]

        invoice = Invoice(
            source_file=name, sha256=doc.sha256,
            supplier_name=fstr(want["supplier_name"]),
            invoice_number=fstr(want["invoice_number"]),
            invoice_date=fdate(want["invoice_date"]),
            service_period_start=fdate(want["service_period_start"]),
            service_period_end=fdate(want["service_period_end"]),
            net_amount=fdec(want["net_amount"]), vat_amount=fdec(want["vat_amount"]),
            total_amount=fdec(want["total_amount"]), currency=fstr(want["currency"]),
            bank_account=fstr(want["bank_account"]), language=want["language"] or None,
        )

        when = to_date(want["invoice_date"])
        vendor, branch, po = want["vendor_id"], want["branch_id"], want["po_or_contract"]
        confirmation = match_confirmation(vendor or None, branch or None, po or None, when, ref,
                                          emergency=not po)
        matched = Matched(vendor=hit(vendor, "from label"), branch=hit(branch, "from label"),
                          po=hit(po, "from label"), confirmation=confirmation, lines=[])

        ctx = Context(invoice=invoice, matched=matched, reference=ref,
                      text_lines=list(doc.text_lines), store=store,
                      is_reminder="reminder" in name.lower(), run_id="rules_check")
        findings = run_rules(ctx)
        decision = decide(findings)
        store.remember(history_row(ctx, run_id="rules_check"))
        store.mark_processed(doc.sha256, name, "rules_check", decision.outcome.value)

        want_codes = {c for c in want["reason_codes"].split(";") if c}
        got_codes = {f.code for f in findings}
        reachable = want_codes - LINE_LEVEL_CODES
        rows.append({
            "file": name, "want": want["outcome"], "got": decision.outcome.value,
            "outcome_ok": want["outcome"] == decision.outcome.value,
            "want_codes": ";".join(sorted(want_codes)) or "-",
            "got_codes": ";".join(sorted(got_codes)) or "-",
            "missed": ";".join(sorted(reachable - got_codes)) or "-",
            "extra": ";".join(sorted(got_codes - want_codes)) or "-",
            "blocked_by_no_lines": ";".join(sorted(want_codes & LINE_LEVEL_CODES)) or "-",
        })

    table = pd.DataFrame(rows)
    correct = int(table.outcome_ok.sum())

    width = max(len(r) for r in table.file)
    print(f"{'file':<{width}}  {'want':<16} {'got':<16} ok   codes got / wanted")
    print("-" * (width + 72))
    for _, r in table.iterrows():
        mark = "  " if r.outcome_ok else "<<"
        print(f"{r.file:<{width}}  {r['want']:<16} {r['got']:<16} {mark}   "
              f"{r.got_codes} / {r.want_codes}")

    print(f"\nOutcome matches the label on {correct}/{len(table)} invoices "
          f"({correct / len(table) * 100:.0f}%)")

    wrong = table[~table.outcome_ok]
    print("\n" + "=" * 90)
    print(f"WRONG OUTCOMES ({len(wrong)})")
    print("=" * 90)
    for _, r in wrong.iterrows():
        blocked = r.blocked_by_no_lines != "-"
        why = ("needs line-level detail the labels do not carry: " + r.blocked_by_no_lines
               if blocked else f"missed {r.missed}, raised extra {r.extra}")
        print(f"  {r.file:<40} wanted {r['want']:<16} got {r['got']:<16}\n      {why}")

    print("\n" + "=" * 90)
    print("PER-CODE RECALL (of the codes this harness can reach)")
    print("=" * 90)
    every = sorted({c for r in table.want_codes for c in r.split(";") if c != "-"})
    for code in every:
        wanted = table[table.want_codes.str.contains(code, regex=False)]
        hits = sum(code in r for r in wanted.got_codes)
        flag = "  (needs line detail - out of reach here)" if code in LINE_LEVEL_CODES else ""
        print(f"  {code:<30} {hits}/{len(wanted)}{flag}")

    out = Path("analysis/tables/step4_rules_vs_labels.csv")
    out.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(out, index=False)

    # Also emit the predictions in outcomes.csv shape so `eval --predictions`
    # can score them. Only file/outcome/reason_codes: the field values came
    # from the labels, so scoring them against the labels would be circular.
    predictions = Path("analysis/tables/step4_predictions.csv")
    table[["file", "got", "got_codes"]].rename(
        columns={"got": "outcome", "got_codes": "reason_codes"}).replace(
        {"reason_codes": {"-": ""}}).to_csv(predictions, index=False)
    store.close()
    print(f"\nwritten to {out}")


if __name__ == "__main__":
    main()
