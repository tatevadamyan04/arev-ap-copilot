"""Founder rules: learned from a queue comment, applied on the next run.

Includes the scenario from the brief end to end: returning CTS-00879.pdf with
"CoolTech bills the call-out fee as a separate line; that is fine for emergency
repairs" must waive CALLOUT_FEE_SEPARATE_LINE for V003 emergencies next time.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from arev_ap.founder_rules import (
    NEVER_WAIVABLE, FounderRule, RuleRefused, apply_rules, load_rules, next_id,
    rule_from_comment, save_rules,
)
from arev_ap.llm import LLMResponse
from arev_ap.models import Finding
from arev_ap.queue_app import Queue, render_text


class Parser:
    """A model that returns a scripted parse of the comment."""

    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls: list[str] = []

    def complete(self, system, user, *, max_tokens=8192, schema=None) -> LLMResponse:
        self.calls.append(user)
        return LLMResponse(text=json.dumps(self.payload), tokens_in=50, tokens_out=20)

    def describe_image(self, *a, **k) -> LLMResponse:  # pragma: no cover
        raise AssertionError("rule parsing never looks at images")


def parse(payload: dict) -> Parser:
    base = {"is_a_rule": True, "vendor_id": None, "category": None, "waives": None,
            "applies_when": None, "condition": None, "why_not": None}
    base.update(payload)
    return Parser(base)


CALLOUT_COMMENT = ("CoolTech bills the call-out fee as a separate line; "
                   "that is fine for emergency repairs")


# --------------------------------------------------------------- parsing
def test_a_comment_becomes_a_rule() -> None:
    client = parse({"vendor_id": "V003", "waives": "CALLOUT_FEE_SEPARATE_LINE",
                    "applies_when": "emergency_repair",
                    "condition": "unplanned repairs with no order"})

    rule = rule_from_comment(CALLOUT_COMMENT, invoice_file="CTS-00879.pdf", vendor_id="V003",
                             category="fridge_repair",
                             raised_codes=["CALLOUT_FEE_SEPARATE_LINE"], existing=[],
                             client=client)

    assert rule.id == "R-001"
    assert rule.vendor_id == "V003"
    assert rule.waives == "CALLOUT_FEE_SEPARATE_LINE"
    assert rule.applies_when == "emergency_repair"
    assert rule.source_comment == CALLOUT_COMMENT
    assert rule.source_invoice == "CTS-00879.pdf"
    assert rule.created_at


def test_a_decision_about_one_invoice_is_not_a_rule() -> None:
    client = parse({"is_a_rule": False, "why_not": "this is a one-off approval"})
    with pytest.raises(RuleRefused, match="one-off"):
        rule_from_comment("Fine, approve it", invoice_file="x.pdf", vendor_id="V003",
                          category="fridge_repair", raised_codes=["VAT_ERROR"],
                          existing=[], client=client)


@pytest.mark.parametrize("code", sorted(NEVER_WAIVABLE))
def test_the_protected_codes_can_never_be_waived(code: str) -> None:
    client = parse({"vendor_id": "V003", "waives": code, "applies_when": "always"})
    with pytest.raises(RuleRefused, match="can never be waived"):
        rule_from_comment(f"{code} is fine for this supplier, ignore it in future",
                          invoice_file="x.pdf", vendor_id="V003", category="fridge_repair",
                          raised_codes=[code], existing=[], client=client)


def test_a_rule_cannot_be_learned_about_a_code_that_was_not_raised() -> None:
    client = parse({"vendor_id": "V003", "waives": "VAT_ERROR", "applies_when": "always"})
    with pytest.raises(RuleRefused, match="was not raised"):
        rule_from_comment("VAT is always fine here", invoice_file="x.pdf", vendor_id="V003",
                          category="fridge_repair", raised_codes=["NO_PO"], existing=[],
                          client=client)


def test_a_rule_for_every_supplier_is_refused() -> None:
    client = parse({"waives": "NO_PO", "applies_when": "always"})
    with pytest.raises(RuleRefused, match="every supplier"):
        rule_from_comment("orders are optional", invoice_file="x.pdf", vendor_id="V003",
                          category="fridge_repair", raised_codes=["NO_PO"], existing=[],
                          client=client)


def test_a_rule_naming_a_different_supplier_is_refused() -> None:
    client = parse({"vendor_id": "V999", "waives": "NO_PO", "applies_when": "always"})
    with pytest.raises(RuleRefused, match="names supplier V999"):
        rule_from_comment("V999 never sends orders", invoice_file="x.pdf", vendor_id="V003",
                          category="fridge_repair", raised_codes=["NO_PO"], existing=[],
                          client=client)


def test_no_model_means_no_rule() -> None:
    with pytest.raises(RuleRefused, match="no model"):
        rule_from_comment("anything", invoice_file="x.pdf", vendor_id="V003", category="c",
                          raised_codes=["NO_PO"], existing=[], client=None)


# --------------------------------------------------------------- storage
def test_rules_round_trip(tmp_path: Path) -> None:
    rule = FounderRule(id="R-001", vendor_id="V003", waives="CALLOUT_FEE_SEPARATE_LINE",
                       applies_when="emergency_repair", source_comment=CALLOUT_COMMENT,
                       source_invoice="CTS-00879.pdf", created_at="2026-12-04T00:00:00+00:00")
    path = tmp_path / "founder_rules.json"
    save_rules(path, [rule])
    assert load_rules(path) == [rule]
    assert next_id(load_rules(path)) == "R-002"


def test_a_protected_rule_is_dropped_even_if_the_file_is_edited_by_hand(tmp_path: Path) -> None:
    """Someone editing founder_rules.json cannot smuggle a protected waiver in."""
    path = tmp_path / "founder_rules.json"
    path.write_text(json.dumps({"rules": [
        {"id": "R-009", "vendor_id": "V003", "waives": "BANK_ACCOUNT_MISMATCH",
         "applies_when": "always"}]}))
    assert load_rules(path) == []


# -------------------------------------------------------------- applying
def _finding(code: str) -> Finding:
    return Finding(code=code, message="something was wrong", evidence=["page 1, line 2: 'x'"])


CALLOUT_RULE = FounderRule(id="R-001", vendor_id="V003", waives="CALLOUT_FEE_SEPARATE_LINE",
                           applies_when="emergency_repair", source_comment=CALLOUT_COMMENT,
                           source_invoice="CTS-00879.pdf", created_at="2026-12-04T00:00:00Z")


def test_the_rule_waives_the_finding_but_keeps_it_visible() -> None:
    active, waived, applied = apply_rules(
        [_finding("CALLOUT_FEE_SEPARATE_LINE")], [CALLOUT_RULE],
        vendor_id="V003", category="fridge_repair", emergency=True,
        has_order=False, monthly_contract=False)

    assert active == []
    assert applied == [("R-001", "CALLOUT_FEE_SEPARATE_LINE")]
    assert len(waived) == 1
    assert "waived by R-001" in waived[0].message
    assert waived[0].code == "CALLOUT_FEE_SEPARATE_LINE"     # the code is not erased
    assert any("founder_rules.json [R-001]" in e for e in waived[0].evidence)
    assert any("CTS-00879.pdf" in e for e in waived[0].evidence)


def test_the_rule_does_not_apply_to_another_supplier() -> None:
    active, waived, _ = apply_rules(
        [_finding("CALLOUT_FEE_SEPARATE_LINE")], [CALLOUT_RULE],
        vendor_id="V004", category="ac_repair", emergency=True,
        has_order=False, monthly_contract=False)
    assert len(active) == 1 and waived == []


def test_the_rule_does_not_apply_outside_its_condition() -> None:
    """The comment said emergencies, so a planned order is not covered."""
    active, waived, _ = apply_rules(
        [_finding("CALLOUT_FEE_SEPARATE_LINE")], [CALLOUT_RULE],
        vendor_id="V003", category="fridge_repair", emergency=False,
        has_order=True, monthly_contract=False)
    assert len(active) == 1 and waived == []


def test_other_findings_are_untouched() -> None:
    active, waived, _ = apply_rules(
        [_finding("CALLOUT_FEE_SEPARATE_LINE"), _finding("VAT_ERROR")], [CALLOUT_RULE],
        vendor_id="V003", category="fridge_repair", emergency=True,
        has_order=False, monthly_contract=False)
    assert [f.code for f in active] == ["VAT_ERROR"]
    assert [f.code for f in waived] == ["CALLOUT_FEE_SEPARATE_LINE"]


@pytest.mark.parametrize("code", sorted(NEVER_WAIVABLE))
def test_a_protected_code_is_refused_at_apply_time_too(code: str) -> None:
    """Even a rule that somehow exists in memory cannot waive these."""
    smuggled = FounderRule.model_construct(
        id="R-666", vendor_id="V003", category=None, waives=code,
        applies_when="always", condition="", source_comment="", source_invoice="",
        created_at="")
    active, waived, applied = apply_rules(
        [_finding(code)], [smuggled], vendor_id="V003", category="fridge_repair",
        emergency=True, has_order=False, monthly_contract=False)
    assert len(active) == 1 and waived == [] and applied == []


def test_a_category_rule_covers_every_supplier_of_that_kind() -> None:
    rule = FounderRule(id="R-002", category="fridge_repair", waives="NO_PO",
                       applies_when="emergency_repair")
    active, waived, _ = apply_rules([_finding("NO_PO")], [rule], vendor_id="V013",
                                    category="fridge_repair", emergency=True,
                                    has_order=False, monthly_contract=False)
    assert active == [] and len(waived) == 1


# -------------------------------------------------------------- the queue
def test_queue_records_decisions_append_only(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "queue.json").write_text(json.dumps({"items": [
        {"file": "a.pdf", "outcome": "NEEDS_REVIEW", "reason_codes": ["VAT_ERROR"],
         "findings": [], "supplier": "V003", "category": "fridge_repair"}]}))

    board = Queue(out)
    board.record("a.pdf", "return", "please correct the VAT")
    board.record("a.pdf", "approve", "actually fine")

    rows = board.decisions()
    assert len(rows) == 2                                # nothing is overwritten
    assert [r["action"] for r in rows] == ["return", "approve"]
    assert board.already_decided()["a.pdf"]["action"] == "approve"


def test_queue_list_shows_findings_and_rules(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "queue.json").write_text(json.dumps({"items": [
        {"file": "CTS-00879.pdf", "outcome": "NEEDS_REVIEW",
         "reason_codes": ["CALLOUT_FEE_SEPARATE_LINE"],
         "findings": [{"code": "CALLOUT_FEE_SEPARATE_LINE", "message": "billed separately",
                       "evidence": ["CTS-00879.pdf page 1, line 12: 'Call-out fee'"]}],
         "supplier": "V003", "branch": "B09", "order": "CT-2026-015", "total": "98400",
         "currency": "AMD", "draft_query": "out/queries/CTS-00879.pdf.md"}]}))
    save_rules(out / "founder_rules.json", [CALLOUT_RULE])

    text = render_text(Queue(out))
    assert "NEEDS_REVIEW" in text
    assert "CALLOUT_FEE_SEPARATE_LINE" in text
    assert "page 1, line 12" in text
    assert "never sent" in text
    assert "R-001" in text


# ------------------------------------------------- the scenario, end to end
def test_returning_cts_00879_waives_the_callout_fee_next_run(tmp_path: Path) -> None:
    """The brief's scenario, from the comment through to the next run."""
    out = tmp_path / "out"
    out.mkdir()
    (out / "queue.json").write_text(json.dumps({"items": [
        {"file": "CTS-00879.pdf", "outcome": "NEEDS_REVIEW",
         "reason_codes": ["CALLOUT_FEE_SEPARATE_LINE"], "findings": [],
         "supplier": "V003", "category": "fridge_repair"}]}))

    board = Queue(out)
    client = parse({"vendor_id": "V003", "waives": "CALLOUT_FEE_SEPARATE_LINE",
                    "applies_when": "emergency_repair",
                    "condition": "unplanned repairs with no purchase order"})

    # 1. The founder returns the invoice with the comment.
    rule = board.propose_rule("CTS-00879.pdf", CALLOUT_COMMENT, client)
    assert rule.waives == "CALLOUT_FEE_SEPARATE_LINE" and rule.vendor_id == "V003"

    # 2. They confirm it, and it is stored.
    board.store_rule(rule)
    board.record("CTS-00879.pdf", "return", CALLOUT_COMMENT, rule_id=rule.id)
    assert (out / "founder_rules.json").exists()

    # 3. On the next run the rule is loaded and the finding is waived.
    reloaded = load_rules(out / "founder_rules.json")
    assert [r.id for r in reloaded] == ["R-001"]

    active, waived, applied = apply_rules(
        [_finding("CALLOUT_FEE_SEPARATE_LINE")], reloaded,
        vendor_id="V003", category="fridge_repair", emergency=True,
        has_order=False, monthly_contract=False)

    assert active == []                                  # no longer counts against the invoice
    assert applied == [("R-001", "CALLOUT_FEE_SEPARATE_LINE")]
    assert "waived by R-001" in waived[0].message        # but it is still shown
    assert CALLOUT_COMMENT in waived[0].message          # with what the founder said

    # 4. And a different CoolTech invoice with a real order is unaffected.
    still_raised, _, _ = apply_rules(
        [_finding("CALLOUT_FEE_SEPARATE_LINE")], reloaded,
        vendor_id="V003", category="fridge_repair", emergency=False,
        has_order=True, monthly_contract=False)
    assert len(still_raised) == 1
