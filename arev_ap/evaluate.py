"""Score a run against a labels file: `python -m arev_ap eval --labels <file>`.

Reports outcome accuracy, the confusion matrix, precision and recall for every
reason code, field-level accuracy after normalisation, and every miss with the
reason it was a miss.

Evaluating must start from an empty state database. The duplicate rules look
back at what the system has seen before, so scoring a folder against a store
that already contains that same folder would report every invoice as a
DUPLICATE of itself. When this module runs the pipeline it therefore uses a
fresh state file, and when it scores an existing run it says which store that
run used so the reader can judge.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field as dataclass_field
from decimal import Decimal
from pathlib import Path
from typing import Iterable

import pandas as pd

from arev_ap.normalize import core_name, digits_only, to_date, to_decimal
from arev_ap.state import number_key

OUTCOMES = ("READY_TO_APPROVE", "NEEDS_REVIEW", "REJECT")

#: Field -> (column in outcomes.csv, column in the labels, how to compare).
FIELD_CHECKS: dict[str, tuple[str, str, str]] = {
    "supplier": ("supplier_name", "supplier_name", "name"),
    "invoice number": ("invoice_number", "invoice_number", "number"),
    "invoice date": ("invoice_date", "invoice_date", "date"),
    "total": ("total_amount", "total_amount", "amount"),
    "currency": ("currency", "currency", "upper"),
    "bank account": ("bank_account", "bank_account", "digits"),
}


def normalise(value: object, how: str) -> str:
    """Make two spellings of the same value compare equal."""
    text = "" if value is None else str(value).strip()
    if not text or text.lower() in ("nan", "none"):
        return ""
    if how == "name":
        return core_name(text)
    if how == "number":
        return number_key(text)
    if how == "date":
        parsed = to_date(text)
        return parsed.isoformat() if parsed else text.casefold()
    if how == "amount":
        parsed = to_decimal(text)
        return str(parsed.normalize()) if parsed is not None else text.casefold()
    if how == "digits":
        return digits_only(text)
    return text.upper()


def split_codes(value: object) -> set[str]:
    """Reason codes are written with ; in the labels and in our own output."""
    text = "" if value is None else str(value)
    return {c.strip() for c in text.replace(",", ";").split(";") if c.strip()
            and c.strip().lower() != "nan"}


@dataclass
class Miss:
    file: str
    kind: str
    expected: str
    predicted: str
    reason: str


@dataclass
class Report:
    total: int
    outcome_correct: int
    confusion: dict[tuple[str, str], int]
    code_stats: dict[str, dict[str, int]]
    field_stats: dict[str, dict[str, int]]
    misses: list[Miss] = dataclass_field(default_factory=list)
    unscored: list[str] = dataclass_field(default_factory=list)
    fields_not_measured: list[str] = dataclass_field(default_factory=list)

    @property
    def accuracy(self) -> float:
        return self.outcome_correct / self.total if self.total else 0.0


def score(predictions: pd.DataFrame, labels: pd.DataFrame) -> Report:
    """Compare one row per file, keyed on the file name."""
    predictions = predictions.set_index("file")
    labels = labels.set_index("file")

    shared = [f for f in labels.index if f in predictions.index]
    unscored = [f for f in labels.index if f not in predictions.index]

    confusion: dict[tuple[str, str], int] = {}
    code_stats: dict[str, dict[str, int]] = {}
    # A predictions file that carries no column for a field has not been
    # measured on it. That is different from reading it and getting it wrong,
    # and reporting 0% for both would be misleading.
    available = {name: check[0] in predictions.columns
                 for name, check in FIELD_CHECKS.items()}
    field_stats = {name: {"correct": 0, "compared": 0, "blank": 0}
                   for name, ok in available.items() if ok}
    misses: list[Miss] = []
    correct = 0

    for file in shared:
        want, got = labels.loc[file], predictions.loc[file]
        want_outcome = str(want["outcome"]).strip()
        got_outcome = str(got["outcome"]).strip()
        confusion[(want_outcome, got_outcome)] = confusion.get((want_outcome, got_outcome), 0) + 1

        want_codes, got_codes = split_codes(want.get("reason_codes")), split_codes(
            got.get("reason_codes"))

        if want_outcome == got_outcome:
            correct += 1
        else:
            misses.append(Miss(
                file=file, kind="outcome", expected=want_outcome, predicted=got_outcome,
                reason=_why(want_codes, got_codes)))

        for code in want_codes | got_codes:
            stats = code_stats.setdefault(code, {"tp": 0, "fp": 0, "fn": 0})
            if code in want_codes and code in got_codes:
                stats["tp"] += 1
            elif code in got_codes:
                stats["fp"] += 1
            else:
                stats["fn"] += 1

        for name, (pred_col, label_col, how) in FIELD_CHECKS.items():
            if not available[name]:
                continue
            expected = normalise(want.get(label_col), how)
            predicted = normalise(got.get(pred_col), how)
            if not expected:
                continue  # the label has nothing to check against
            field_stats[name]["compared"] += 1
            if not predicted:
                field_stats[name]["blank"] += 1
                misses.append(Miss(file=file, kind=f"field: {name}",
                                   expected=str(want.get(label_col)), predicted="(not read)",
                                   reason="the field was not extracted"))
            elif expected == predicted:
                field_stats[name]["correct"] += 1
            else:
                misses.append(Miss(file=file, kind=f"field: {name}",
                                   expected=str(want.get(label_col)),
                                   predicted=str(got.get(pred_col)),
                                   reason="read, but different after normalisation"))

    return Report(total=len(shared), outcome_correct=correct, confusion=confusion,
                  code_stats=code_stats, field_stats=field_stats, misses=misses,
                  unscored=unscored,
                  fields_not_measured=sorted(n for n, ok in available.items() if not ok))


def _why(want_codes: set[str], got_codes: set[str]) -> str:
    missed, extra = sorted(want_codes - got_codes), sorted(got_codes - want_codes)
    parts = []
    if missed:
        parts.append(f"did not raise {', '.join(missed)}")
    if extra:
        parts.append(f"raised {', '.join(extra)} which the label does not have")
    return "; ".join(parts) or "same reason codes but a different outcome"


# ------------------------------------------------------------------ report
def render(report: Report, source: str) -> str:
    out: list[str] = []
    add = out.append

    add(f"Scored {report.total} invoices from {source}")
    if report.unscored:
        add(f"NOT SCORED - in the labels but not in the run ({len(report.unscored)}): "
            + ", ".join(report.unscored))

    add("")
    add("=" * 78)
    add(f"OUTCOME ACCURACY   {report.outcome_correct}/{report.total}   "
        f"{report.accuracy * 100:.1f}%")
    add("=" * 78)

    add("")
    add("CONFUSION MATRIX (rows = label, columns = what we decided)")
    header = "  " + " " * 20 + "".join(f"{o:>18}" for o in OUTCOMES)
    add(header)
    for want in OUTCOMES:
        cells = "".join(f"{report.confusion.get((want, got), 0):>18}" for got in OUTCOMES)
        add(f"  {want:<20}{cells}")

    add("")
    add("PER REASON CODE")
    add(f"  {'code':<30}{'TP':>4}{'FP':>4}{'FN':>4}{'precision':>11}{'recall':>9}{'F1':>8}")
    for code in sorted(report.code_stats):
        s = report.code_stats[code]
        precision = s["tp"] / (s["tp"] + s["fp"]) if s["tp"] + s["fp"] else 0.0
        recall = s["tp"] / (s["tp"] + s["fn"]) if s["tp"] + s["fn"] else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        add(f"  {code:<30}{s['tp']:>4}{s['fp']:>4}{s['fn']:>4}"
            f"{precision:>11.2f}{recall:>9.2f}{f1:>8.2f}")

    add("")
    add("FIELD ACCURACY (after normalising spelling, separators and formats)")
    add(f"  {'field':<18}{'correct':>9}{'compared':>10}{'accuracy':>10}{'not read':>10}")
    for name, s in report.field_stats.items():
        rate = s["correct"] / s["compared"] * 100 if s["compared"] else 0.0
        add(f"  {name:<18}{s['correct']:>9}{s['compared']:>10}{rate:>9.1f}%{s['blank']:>10}")
    if report.fields_not_measured:
        add(f"  not measured - this run reports no such column: "
            f"{', '.join(report.fields_not_measured)}")

    outcome_misses = [m for m in report.misses if m.kind == "outcome"]
    field_misses = [m for m in report.misses if m.kind != "outcome"]

    add("")
    add("=" * 78)
    add(f"EVERY WRONG OUTCOME ({len(outcome_misses)})")
    add("=" * 78)
    for miss in outcome_misses or []:
        add(f"  {miss.file}")
        add(f"      label {miss.expected} -> we said {miss.predicted}")
        add(f"      {miss.reason}")
    if not outcome_misses:
        add("  none")

    add("")
    add(f"EVERY WRONG FIELD ({len(field_misses)})")
    add("-" * 78)
    for miss in field_misses[:60]:
        add(f"  {miss.file:<40} {miss.kind}")
        add(f"      expected {miss.expected!r}, got {miss.predicted!r} ({miss.reason})")
    if len(field_misses) > 60:
        add(f"  ... and {len(field_misses) - 60} more")
    if not field_misses:
        add("  none")

    return "\n".join(out)


# -------------------------------------------------------------------- entry
def evaluate(labels_path: Path | str, predictions_path: Path | str) -> Report:
    labels = pd.read_csv(labels_path, dtype=str).fillna("")
    predictions = pd.read_csv(predictions_path, dtype=str).fillna("")
    return score(predictions, labels)


def evaluate_folder(labels_path: Path | str, input_dir: Path | str, out_dir: Path | str,
                    settings, client=None, data_dir: Path | str | None = None) -> Report:
    """Run the pipeline on a FRESH state database, then score it.

    The duplicate rules consult history, so reusing a store that already holds
    this folder would report every invoice as a duplicate of itself. The state
    file is removed before the run for exactly that reason.
    """
    from arev_ap.pipeline import run as run_pipeline

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "state.sqlite3").unlink(missing_ok=True)

    run_pipeline(input_dir, out_dir, settings, client=client, data_dir=data_dir)
    return evaluate(labels_path, out_dir / "outcomes.csv")
