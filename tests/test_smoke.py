"""Smoke test: the package imports and the CLI exposes its three commands.

Runs without an API key.
"""

from __future__ import annotations

import csv
import importlib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from arev_ap.cli import app
from arev_ap.config import COLUMNS

MODULES = [
    "arev_ap.config",
    "arev_ap.models",
    "arev_ap.ingest",
    "arev_ap.extract",
    "arev_ap.normalize",
    "arev_ap.match",
    "arev_ap.rules",
    "arev_ap.founder_rules",
    "arev_ap.drafts",
    "arev_ap.state",
    "arev_ap.logging_",
    "arev_ap.queue_app",
    "arev_ap.pipeline",
    "arev_ap.evaluate",
    "arev_ap.llm",
]


def test_every_module_imports() -> None:
    for name in MODULES:
        importlib.import_module(name)


# Which file each COLUMNS group is read from, relative to data/part2/.
COLUMN_SOURCES = {
    "purchase_orders": "purchase_orders.csv",
    "branch_confirmations": "branch_confirmations.csv",
    "vendors": "vendors.csv",
    "labels": "labels_dev.csv",
}


@pytest.mark.parametrize("group,filename", sorted(COLUMN_SOURCES.items()))
def test_mapped_columns_exist_in_the_csv(group: str, filename: str) -> None:
    """Every column the code asks for is really a header in the file."""
    path = Path("data/part2") / filename
    if not path.exists():
        pytest.skip(f"{path} not present")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        headers = set(next(csv.reader(handle)))
    missing = {key: col for key, col in COLUMNS[group].items() if col not in headers}
    assert not missing, f"{filename} has no column for: {missing}"


def test_cli_lists_run_eval_and_queue() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("run", "eval", "queue"):
        assert command in result.output
