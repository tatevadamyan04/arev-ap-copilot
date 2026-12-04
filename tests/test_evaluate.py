"""evaluate.py: scoring a run against labels. Pure comparison, no model."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from arev_ap.evaluate import FIELD_CHECKS, normalise, render, score, split_codes


def frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows).fillna("")


def test_outcome_accuracy_and_confusion() -> None:
    labels = frame([
        {"file": "a", "outcome": "READY_TO_APPROVE", "reason_codes": ""},
        {"file": "b", "outcome": "NEEDS_REVIEW", "reason_codes": "VAT_ERROR"},
        {"file": "c", "outcome": "REJECT", "reason_codes": "DUPLICATE"},
    ])
    predictions = frame([
        {"file": "a", "outcome": "READY_TO_APPROVE", "reason_codes": ""},
        {"file": "b", "outcome": "READY_TO_APPROVE", "reason_codes": ""},
        {"file": "c", "outcome": "REJECT", "reason_codes": "DUPLICATE"},
    ])

    report = score(predictions, labels)

    assert report.total == 3
    assert report.outcome_correct == 2
    assert report.accuracy == pytest.approx(2 / 3)
    assert report.confusion[("NEEDS_REVIEW", "READY_TO_APPROVE")] == 1
    assert report.confusion[("REJECT", "REJECT")] == 1


def test_per_code_precision_and_recall() -> None:
    labels = frame([
        {"file": "a", "outcome": "NEEDS_REVIEW", "reason_codes": "VAT_ERROR"},
        {"file": "b", "outcome": "NEEDS_REVIEW", "reason_codes": "VAT_ERROR"},
        {"file": "c", "outcome": "READY_TO_APPROVE", "reason_codes": ""},
    ])
    predictions = frame([
        {"file": "a", "outcome": "NEEDS_REVIEW", "reason_codes": "VAT_ERROR"},
        {"file": "b", "outcome": "NEEDS_REVIEW", "reason_codes": "TOTAL_MISMATCH"},
        {"file": "c", "outcome": "NEEDS_REVIEW", "reason_codes": "VAT_ERROR"},
    ])

    stats = score(predictions, labels).code_stats
    assert stats["VAT_ERROR"] == {"tp": 1, "fp": 1, "fn": 1}
    assert stats["TOTAL_MISMATCH"] == {"tp": 0, "fp": 1, "fn": 0}


def test_every_miss_is_listed_with_a_reason() -> None:
    labels = frame([{"file": "a", "outcome": "REJECT", "reason_codes": "DUPLICATE"}])
    predictions = frame([{"file": "a", "outcome": "NEEDS_REVIEW", "reason_codes": "VAT_ERROR"}])

    misses = score(predictions, labels).misses
    outcome_miss = next(m for m in misses if m.kind == "outcome")
    assert "did not raise DUPLICATE" in outcome_miss.reason
    assert "raised VAT_ERROR" in outcome_miss.reason


# ------------------------------------------------------------ field scoring
@pytest.mark.parametrize("expected,predicted,how", [
    ("264000", "264 000,00", "amount"),
    ("264000.00", "264,000.00", "amount"),
    ("2026-12-01", "01.12.2026", "date"),
    ("VS/26/1187", "VS-26-1187", "number"),
    ("2470012345678901", "2470 0123 4567 8901", "digits"),
    ("amd", "AMD", "upper"),
    ("CoolTech Service LLC", "CoolTech Service", "name"),
])
def test_normalisation_makes_equivalent_spellings_match(expected, predicted, how) -> None:
    assert normalise(expected, how) == normalise(predicted, how)


def test_field_accuracy_counts_read_wrong_and_not_read_separately() -> None:
    labels = frame([
        {"file": "a", "outcome": "X", "reason_codes": "", "total_amount": "264000",
         "currency": "AMD"},
        {"file": "b", "outcome": "X", "reason_codes": "", "total_amount": "100",
         "currency": "AMD"},
        {"file": "c", "outcome": "X", "reason_codes": "", "total_amount": "200",
         "currency": "AMD"},
    ])
    predictions = frame([
        {"file": "a", "outcome": "X", "reason_codes": "", "total_amount": "264 000,00",
         "currency": "AMD"},          # same number, written differently
        {"file": "b", "outcome": "X", "reason_codes": "", "total_amount": "999",
         "currency": "AMD"},          # read, wrong
        {"file": "c", "outcome": "X", "reason_codes": "", "total_amount": "",
         "currency": "AMD"},          # not read at all
    ])

    stats = score(predictions, labels).field_stats["total"]
    assert stats == {"correct": 1, "compared": 3, "blank": 1}


def test_a_missing_column_is_not_measured_rather_than_scored_zero() -> None:
    """Scoring a predictions file with no bank_account column must not claim 0%."""
    labels = frame([{"file": "a", "outcome": "X", "reason_codes": "",
                     "bank_account": "2470012345678901"}])
    predictions = frame([{"file": "a", "outcome": "X", "reason_codes": ""}])

    report = score(predictions, labels)
    assert "bank account" in report.fields_not_measured
    assert "bank account" not in report.field_stats


def test_files_in_the_labels_but_not_in_the_run_are_reported() -> None:
    labels = frame([{"file": "a", "outcome": "X", "reason_codes": ""},
                    {"file": "b", "outcome": "X", "reason_codes": ""}])
    predictions = frame([{"file": "a", "outcome": "X", "reason_codes": ""}])

    report = score(predictions, labels)
    assert report.unscored == ["b"]
    assert report.total == 1           # accuracy is over what was actually scored


def test_codes_split_on_either_separator() -> None:
    assert split_codes("A;B") == {"A", "B"}
    assert split_codes("A,B") == {"A", "B"}
    assert split_codes("") == set()
    assert split_codes(None) == set()


def test_render_produces_every_requested_section() -> None:
    labels = frame([{"file": "a", "outcome": "REJECT", "reason_codes": "DUPLICATE",
                     "total_amount": "100"}])
    predictions = frame([{"file": "a", "outcome": "NEEDS_REVIEW", "reason_codes": "VAT_ERROR",
                          "total_amount": "100"}])
    text = render(score(predictions, labels), "test")

    for section in ("OUTCOME ACCURACY", "CONFUSION MATRIX", "PER REASON CODE",
                    "FIELD ACCURACY", "EVERY WRONG OUTCOME", "EVERY WRONG FIELD"):
        assert section in text


# ---------------------------------------------------- fresh state database
def test_evaluate_folder_starts_from_an_empty_state_db(tmp_path: Path) -> None:
    """A store left over from a previous run would make every invoice a duplicate."""
    import shutil

    from arev_ap.evaluate import evaluate_folder
    from tests.test_pipeline import REFERENCE, SETTINGS, ReadableClient

    invoices = Path(__file__).resolve().parents[1] / "data" / "part2" / "invoices"
    if not invoices.is_dir():
        pytest.skip("dev invoices not present")

    folder = tmp_path / "in"
    folder.mkdir()
    shutil.copy(invoices / "MT-2026-1101.pdf", folder / "MT-2026-1101.pdf")
    labels = tmp_path / "labels.csv"
    labels.write_text("file,outcome,reason_codes\nMT-2026-1101.pdf,NEEDS_REVIEW,NO_PO\n")

    out = tmp_path / "out"
    first = evaluate_folder(labels, folder, out, SETTINGS, client=ReadableClient(),
                            data_dir=REFERENCE)
    second = evaluate_folder(labels, folder, out, SETTINGS, client=ReadableClient(),
                             data_dir=REFERENCE)

    # Without the reset, the second pass would see the first in history and
    # score the invoice as a DUPLICATE, so the two runs would disagree.
    assert first.total == second.total == 1
    assert first.outcome_correct == second.outcome_correct
    assert first.confusion == second.confusion
