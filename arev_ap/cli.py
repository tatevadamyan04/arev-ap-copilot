"""Command line: `python -m arev_ap run|eval|queue`."""

from __future__ import annotations

import json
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
    data: Path = typer.Option(None, "--data", help="Folder holding vendors.csv and friends."),
) -> None:
    """Process every invoice in a folder and prepare a decision for each."""
    import os

    from arev_ap.config import load_settings
    from arev_ap.llm import get_client
    from arev_ap.pipeline import run as run_pipeline

    if not input.is_dir():
        typer.echo(f"not a folder: {input}")
        raise typer.Exit(code=2)

    settings = load_settings()
    has_key = bool(settings.llm_api_key or os.getenv("ANTHROPIC_API_KEY"))
    if not has_key:
        typer.echo("No LLM_API_KEY: invoices cannot be read, so every one of them will "
                   "come back NEEDS_REVIEW with EXTRACTION_FAILED.")
    client = get_client(settings) if has_key else None

    report = run_pipeline(input, out, settings, client=client,
                          data_dir=data or (settings.data_dir / "part2"))

    typer.echo(f"\nrun {report.run_id}: {report.input_files} files "
               f"({report.processed} processed, {report.skipped} already done)")
    for outcome, count in sorted(report.counts().items()):
        typer.echo(f"  {outcome:<18} {count}")
    # A bare "cost $0.0000" is indistinguishable from a provider that never got
    # called, so say which it is: tokens were spent, we just were not told the
    # price. Only worth saying when there was something to price.
    priced = settings.price_in_per_mtok or settings.price_out_per_mtok
    cost = (f"cost ${float(report.usage.cost_usd):.4f}" if priced
            else "cost unpriced (set PRICE_IN_PER_MTOK / PRICE_OUT_PER_MTOK)")
    typer.echo(f"  tokens {report.usage.tokens_in:,} in / {report.usage.tokens_out:,} out"
               f"   {cost}")
    typer.echo(f"  written to {out}/outcomes.json, outcomes.csv, queue.json, "
               f"queries/, log.jsonl")


@app.command()
def eval(
    labels: Path = typer.Option(..., "--labels", help="CSV of correct outcomes and key fields."),
    out: Path = typer.Option(Path("out"), "--out", help="Folder holding the run to score."),
    input: Path = typer.Option(None, "--input",
                               help="Re-run this folder on a fresh state DB, then score it."),
    predictions: Path = typer.Option(None, "--predictions",
                                     help="Score this outcomes.csv instead of <out>/."),
) -> None:
    """Print accuracy of a run against a labels file.

    With --input the folder is processed again from an empty state database,
    which is the only way the duplicate checks score honestly: a store that
    already holds these invoices would call every one of them a duplicate of
    itself.
    """
    import os

    from arev_ap.config import load_settings
    from arev_ap.evaluate import evaluate, evaluate_folder, render
    from arev_ap.llm import get_client

    if not labels.exists():
        typer.echo(f"no labels file at {labels}")
        raise typer.Exit(code=2)

    settings = load_settings()
    if input is not None:
        has_key = bool(settings.llm_api_key or os.getenv("ANTHROPIC_API_KEY"))
        if not has_key:
            typer.echo("No LLM_API_KEY: nothing can be read, so every invoice will score "
                       "as NEEDS_REVIEW / EXTRACTION_FAILED.")
        report = evaluate_folder(labels, input, out, settings,
                                 client=get_client(settings) if has_key else None,
                                 data_dir=settings.data_dir / "part2")
        source = f"a fresh run of {input}"
    else:
        target = predictions or (out / "outcomes.csv")
        if not target.exists():
            typer.echo(f"no run to score at {target}. Use --input to run one first.")
            raise typer.Exit(code=2)
        report = evaluate(labels, target)
        source = str(target)

    typer.echo(render(report, source))


@app.command()
def queue(
    out: Path = typer.Option(Path("out"), "--out", help="Folder holding the run to review."),
    list: bool = typer.Option(False, "--list", help="Print the queue instead of deciding."),
    approve: str = typer.Option(None, "--approve", metavar="FILE", help="Approve one invoice."),
    ret: str = typer.Option(None, "--return", metavar="FILE", help="Return one invoice."),
    reject: str = typer.Option(None, "--reject", metavar="FILE", help="Reject one invoice."),
    comment: str = typer.Option("", "--comment", help="Why - and a rule for next time."),
) -> None:
    """Approve, return or reject invoices. Prepares decisions; never pays.

    With no arguments this tells you how to open the web page. `--list` prints
    the queue. A comment that states a standing rule is offered back for you to
    confirm before it is stored.
    """
    from arev_ap.founder_rules import RuleRefused
    from arev_ap.queue_app import ACTIONS, Queue, render_text, _client

    board = Queue(out)
    chosen = [(name, value) for name, value in
              (("approve", approve), ("return", ret), ("reject", reject)) if value]

    if len(chosen) > 1:
        typer.echo("choose one of --approve, --return, --reject")
        raise typer.Exit(code=2)

    if not chosen:
        typer.echo(render_text(board) if list else
                   f"streamlit run arev_ap/queue_app.py -- --out {out}\n"
                   f"or: arev-ap queue --list --out {out}")
        return

    action, file = chosen[0]
    if board.find(file) is None:
        typer.echo(f"{file} is not in {board.queue_path}")
        raise typer.Exit(code=2)

    # "approve" + "ed" is "approveed". Only this verb ends in a silent e.
    past = action.rstrip("e") + "ed"

    rule = None
    if comment.strip():
        try:
            rule = board.propose_rule(file, comment, _client())
        except RuleRefused as refused:
            typer.echo(f"No rule stored: {refused}")

    if rule is not None:
        typer.echo("\nThis comment reads as a standing rule:")
        typer.echo(json.dumps(rule.model_dump(), ensure_ascii=False, indent=2))
        typer.echo(f"\n  {rule.describe()}")
        if typer.confirm("Store it and apply it on the next run?", default=False):
            board.store_rule(rule)
            board.record(file, action, comment, rule_id=rule.id)
            typer.echo(f"{past} {file}; stored {rule.id}.")
            return
        typer.echo("Rule discarded.")

    board.record(file, action, comment)
    typer.echo(f"{past} {file}. Recorded in {board.decisions_path}. "
               "Nothing was sent.")


if __name__ == "__main__":
    app()
