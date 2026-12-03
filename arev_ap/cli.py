"""Command line: `python -m arev_ap run|eval|queue`."""

from __future__ import annotations

from pathlib import Path

import typer

app = typer.Typer(
    add_completion=False,
    help="Prepare Arev Pharmacy invoices for founder approval.",
    no_args_is_help=True,
)


@app.command()
def run(
    input: Path = typer.Option(..., "--input", help="Folder of invoice files to process."),
    out: Path = typer.Option(Path("out"), "--out", help="Where outcomes, drafts and logs go."),
) -> None:
    """Process every invoice in a folder and prepare a decision for each."""
    typer.echo(f"not implemented yet: run --input {input} --out {out}")
    raise typer.Exit(code=1)


@app.command()
def eval(
    labels: Path = typer.Option(..., "--labels", help="CSV of correct outcomes and key fields."),
    out: Path = typer.Option(Path("out"), "--out", help="Folder holding the run to score."),
) -> None:
    """Print accuracy of the last run against a labels file."""
    typer.echo(f"not implemented yet: eval --labels {labels} --out {out}")
    raise typer.Exit(code=1)


@app.command()
def queue(
    out: Path = typer.Option(Path("out"), "--out", help="Folder holding the run to review."),
) -> None:
    """Open the approval queue so the founder can approve, return or reject."""
    typer.echo(f"not implemented yet: queue --out {out}")
    raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
