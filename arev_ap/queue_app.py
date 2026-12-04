"""The founder's approval queue: a Streamlit page and a command-line fallback.

Both go through the same functions below, so a decision made at the terminal
and one made in the browser are recorded identically.

The queue prepares decisions. It never pays and never sends anything. A comment
left here is the only place a founder rule can come from - never invoice text.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from arev_ap.founder_rules import (
    FounderRule, RuleRefused, load_rules, rule_from_comment, save_rules,
)
from arev_ap.llm import LLMClient

Action = Literal["approve", "return", "reject"]
ACTIONS = ("approve", "return", "reject")

ORDER = ("READY_TO_APPROVE", "NEEDS_REVIEW", "REJECT")


def money(raw: object) -> str:
    """Amounts side by side are only comparable if they are formatted alike.

    The queue showed "90000" next to "372000.00" because each came straight
    from whatever the invoice printed.
    """
    if raw in (None, ""):
        return "?"
    try:
        return f"{Decimal(str(raw)):,.2f}"
    except (ArithmeticError, ValueError):
        return str(raw)


@dataclass
class Queue:
    out_dir: Path

    @property
    def queue_path(self) -> Path:
        return self.out_dir / "queue.json"

    @property
    def decisions_path(self) -> Path:
        return self.out_dir / "decisions.jsonl"

    @property
    def rules_path(self) -> Path:
        return self.out_dir / "founder_rules.json"

    def items(self) -> list[dict[str, Any]]:
        if not self.queue_path.exists():
            return []
        return json.loads(self.queue_path.read_text(encoding="utf-8")).get("items", [])

    def find(self, file: str) -> dict[str, Any] | None:
        return next((i for i in self.items() if i["file"] == file), None)

    def decisions(self) -> list[dict[str, Any]]:
        if not self.decisions_path.exists():
            return []
        return [json.loads(line) for line in
                self.decisions_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def already_decided(self) -> dict[str, dict[str, Any]]:
        """The last decision per invoice, so the page shows what has been done."""
        latest: dict[str, dict[str, Any]] = {}
        for row in self.decisions():
            latest[row["file"]] = row
        return latest

    # ----------------------------------------------------------- recording
    def record(self, file: str, action: Action, comment: str = "", *,
               rule_id: str | None = None, by: str = "founder") -> dict[str, Any]:
        """Append one decision. Append-only: a decision is never rewritten."""
        row = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "file": file, "action": action, "comment": comment or "",
            "by": by, "rule_id": rule_id,
        }
        self.decisions_path.parent.mkdir(parents=True, exist_ok=True)
        with self.decisions_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            handle.flush()
        return row

    # --------------------------------------------------------- rule making
    def propose_rule(self, file: str, comment: str,
                     client: LLMClient | None) -> FounderRule:
        """Read a comment into a rule for the founder to confirm. Does not store it."""
        item = self.find(file)
        if item is None:
            raise RuleRefused(f"{file} is not in the queue")
        return rule_from_comment(
            comment, invoice_file=file, vendor_id=item.get("supplier"),
            category=item.get("category"), raised_codes=list(item.get("reason_codes") or []),
            existing=load_rules(self.rules_path), client=client)

    def store_rule(self, rule: FounderRule) -> FounderRule:
        """Keep a rule the founder has confirmed."""
        rules = load_rules(self.rules_path)
        save_rules(self.rules_path, [*rules, rule])
        return rule

    def rules(self) -> list[FounderRule]:
        return load_rules(self.rules_path)


# --------------------------------------------------------------- rendering
def summarise(items: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {name: [] for name in ORDER}
    for item in items:
        grouped.setdefault(item["outcome"], []).append(item)
    return grouped


def render_text(queue: Queue) -> str:
    """`queue --list` output."""
    items = queue.items()
    if not items:
        return f"nothing in {queue.queue_path}. Run `arev-ap run --input <folder>` first."

    decided = queue.already_decided()
    out: list[str] = [f"{len(items)} invoices in {queue.queue_path}", ""]

    for outcome in ORDER:
        group = summarise(items).get(outcome, [])
        if not group:
            continue
        out.append("=" * 78)
        out.append(f"{outcome}  ({len(group)})")
        out.append("=" * 78)
        for item in group:
            mark = f"  [{decided[item['file']]['action'].upper()}]" if item["file"] in decided else ""
            out.append(f"\n  {item['file']}{mark}")
            out.append(f"      supplier {item.get('supplier') or '?'}   "
                       f"branch {item.get('branch') or '?'}   "
                       f"order {item.get('order') or '-'}   "
                       f"total {money(item.get('total'))} {item.get('currency') or ''}")
            if item.get("low_confidence_fields"):
                out.append(f"      low confidence: {', '.join(item['low_confidence_fields'])}")
            for finding in item.get("findings") or []:
                out.append(f"      - {finding['code']}: {finding['message']}")
                for evidence in finding.get("evidence", [])[:3]:
                    out.append(f"          {evidence}")
            if item.get("draft_query"):
                out.append(f"      draft query: {item['draft_query']}  (saved, never sent)")

    rules = queue.rules()
    if rules:
        out += ["", "=" * 78, f"FOUNDER RULES IN FORCE ({len(rules)})", "=" * 78]
        out += [f"  {r.describe()}" for r in rules]
    return "\n".join(out)


# ------------------------------------------------------------- streamlit
def main() -> None:  # pragma: no cover - exercised by hand, not in tests
    """streamlit run arev_ap/queue_app.py -- --out out"""
    import sys

    import streamlit as st

    out_dir = Path(sys.argv[sys.argv.index("--out") + 1]) if "--out" in sys.argv else Path("out")
    queue = Queue(out_dir)

    st.set_page_config(page_title="Arev invoices", layout="wide")
    st.title("Invoices waiting for you")
    st.caption("This page prepares decisions. It never pays and never sends anything.")

    items = queue.items()
    if not items:
        st.warning(f"Nothing in {queue.queue_path}. Run `arev-ap run --input <folder>` first.")
        return

    decided = queue.already_decided()
    grouped = summarise(items)

    client = _client()
    counts = " · ".join(f"{name.replace('_', ' ').title()}: {len(grouped.get(name, []))}"
                        for name in ORDER)
    st.write(counts)

    for outcome in ORDER:
        group = grouped.get(outcome, [])
        if not group:
            continue
        st.header(f"{outcome.replace('_', ' ').title()} ({len(group)})")

        for item in group:
            file = item["file"]
            done = decided.get(file)
            label = f"{file}" + (f"  —  already {done['action']}ed" if done else "")
            with st.expander(label, expanded=outcome != "READY_TO_APPROVE" and not done):
                left, right = st.columns([3, 2])

                with left:
                    st.subheader("What we read")
                    st.table({
                        "field": ["supplier", "branch", "order", "invoice number", "total"],
                        "value": [item.get("supplier") or "-", item.get("branch") or "-",
                                  item.get("order") or "-", item.get("invoice_number") or "-",
                                  f"{money(item.get('total'))} {item.get('currency') or ''}"],
                    })
                    if item.get("low_confidence_fields"):
                        st.warning("Not found on the line the model cited: "
                                   + ", ".join(item["low_confidence_fields"]))

                    if item.get("findings"):
                        st.subheader("What we could not accept")
                        for finding in item["findings"]:
                            st.markdown(f"**{finding['code']}** — {finding['message']}")
                            for evidence in finding.get("evidence", []):
                                st.caption(f"↳ {evidence}")

                    if item.get("draft_query"):
                        st.subheader("Drafted query (saved, never sent)")
                        path = Path(item["draft_query"])
                        if path.exists():
                            st.code(path.read_text(encoding="utf-8"), language="markdown")

                with right:
                    st.subheader("Your decision")
                    comment = st.text_area("Comment", key=f"c-{file}",
                                           placeholder="Why, or a rule for next time")
                    one, two, three = st.columns(3)
                    for column, action, text in ((one, "approve", "Approve"),
                                                 (two, "return", "Return"),
                                                 (three, "reject", "Reject")):
                        if column.button(text, key=f"{action}-{file}",
                                         type="primary" if action == "approve" else "secondary"):
                            _decide(st, queue, file, action, comment, client)


def _decide(st, queue: Queue, file: str, action: str, comment: str, client) -> None:  # pragma: no cover
    """Record the decision, and offer the rule if the comment states one."""
    rule = None
    if comment.strip():
        try:
            rule = queue.propose_rule(file, comment, client)
        except RuleRefused as refused:
            st.info(f"No rule stored: {refused}")

    if rule is not None:
        st.success("This comment looks like a standing rule:")
        st.json(rule.model_dump())
        st.caption(rule.describe())
        if st.button("Yes, store this rule", key=f"rule-{file}"):
            queue.store_rule(rule)
            queue.record(file, action, comment, rule_id=rule.id)
            st.success(f"Stored {rule.id}. It will be applied on the next run.")
            return
        if st.button("No, just this once", key=f"norule-{file}"):
            queue.record(file, action, comment)
            st.success(f"{action.title()}ed. No rule stored.")
            return
    else:
        queue.record(file, action, comment)
        st.success(f"{action.title()}ed.")


def _client():  # pragma: no cover
    import os

    from arev_ap.config import load_settings
    from arev_ap.llm import get_client

    settings = load_settings()
    if settings.llm_api_key or os.getenv("ANTHROPIC_API_KEY"):
        return get_client(settings)
    return None


if __name__ == "__main__":  # pragma: no cover
    main()
