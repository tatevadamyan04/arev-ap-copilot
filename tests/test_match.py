"""match.py against the real reference data. No model except where stated."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from rapidfuzz import fuzz

from arev_ap.llm import FakeLLMClient, LLMResponse
from arev_ap.match import (
    match_invoice,
    NAME_THRESHOLD, VENDOR_SCORER, Reference, col, match_branch, match_confirmation,
    match_lines, match_po, match_vendor,
)
from arev_ap.normalize import core_name

DATA = Path(__file__).resolve().parents[1] / "data" / "part2"
pytestmark = pytest.mark.skipif(not (DATA / "vendors.csv").exists(), reason="reference data absent")


@pytest.fixture(scope="module")
def ref() -> Reference:
    return Reference.load(DATA)


# ------------------------------------------------------------------ vendor
def test_tax_number_matches_exactly(ref: Reference) -> None:
    got = match_vendor("whatever the letterhead says", "ՀՎՀՀ 00845123", ref)
    assert got.value == "V001" and "tax number" in got.how


def test_tax_number_beats_a_wrong_name(ref: Reference) -> None:
    """A name that looks like another supplier must not override an exact TIN."""
    got = match_vendor("CoolTech Service LLC", "00845123", ref)
    assert got.value == "V001"


@pytest.mark.parametrize("printed,expected", [
    ("«Մաքուր Տուն» ՍՊԸ", "V001"),
    ("Maqur Tun LLC", "V001"),
    ("ООО «ПакетСервис»", "V006"),
    ("CoolTech Service LLC", "V003"),
    ("«Փեյփեր Փլյուս» ՍՊԸ", "V005"),
    ("Frost Medical Equipment LLC", "V009"),
    ("ООО «Климат Про»", "V004"),
])
def test_names_match_across_three_scripts(printed: str, expected: str, ref: Reference) -> None:
    assert match_vendor(printed, None, ref).value == expected


def test_unknown_supplier_is_not_matched_to_anyone(ref: Reference) -> None:
    """Regression: FastFix is in no invoice we have an order for.

    It once scored 86/100 against CoolTech on the shared word "Service" and
    would have been paid as CoolTech. An unknown supplier must come back
    unmatched so rules.py can raise UNKNOWN_VENDOR.
    """
    got = match_vendor("FastFix Service LLC", "03998877", ref)
    assert got.value is None
    assert not got.found


def test_no_two_vendors_collide_at_the_threshold(ref: Reference) -> None:
    """Safety property: no supplier's name resolves to a different supplier."""
    names = [(core_name(row[col("vendors", key)]), row[col("vendors", "vendor_id")])
             for _, row in ref.vendors.iterrows()
             for key in ("name", "name_local") if row[col("vendors", key)]]
    collisions = [
        (a_id, b_id, a) for a, a_id in names for b, b_id in names
        if a_id != b_id and VENDOR_SCORER(a, b) >= NAME_THRESHOLD
    ]
    assert collisions == []


def test_nothing_to_go_on(ref: Reference) -> None:
    assert match_vendor(None, None, ref).value is None
    assert match_vendor("", "", ref).value is None


# ------------------------------------------------------------------ branch
@pytest.mark.parametrize("printed,expected", [
    ("Կենտրոն, Աբովյան 20", "B01"),
    ("Kentron, 20 Abovyan St", "B01"),
    ("Давташен, Давташен 2-й квартал 14", "B03"),
    ("Դավթաշեն, Դավթաշեն 2-րդ թաղ. 14", "B03"),
    ("Malatia, 47 Sebastia St", "B05"),
    ("Էրեբունի, Էրեբունու 22", "B07"),
    ("Нор Норк, пр. Гая 15", "B08"),
    ("Nubarashen", "B12"),
])
def test_branch_aliases_in_three_languages(printed: str, expected: str) -> None:
    assert match_branch(printed).value == expected


def test_unknown_branch_is_not_guessed() -> None:
    assert match_branch("Some Other Town, 1 Nowhere St").value is None
    assert match_branch(None).value is None


# ---------------------------------------------------------------------- PO
def test_quoted_order_number_is_used_as_is(ref: Reference) -> None:
    got = match_po("CT-2026-001", "V001", "B01", date(2026, 12, 1), ref)
    assert got.value == "CT-2026-001" and "quoted" in got.how


def test_quoted_number_we_do_not_have_is_not_silently_replaced(ref: Reference) -> None:
    got = match_po("PO-9999-9999", "V001", "B01", date(2026, 12, 1), ref)
    assert got.value is None and "not in our orders" in got.how


def test_order_is_inferred_when_none_is_quoted(ref: Reference) -> None:
    got = match_po(None, "V001", "B01", date(2026, 12, 1), ref)
    assert got.value == "CT-2026-001"


def test_no_order_for_this_supplier_and_branch(ref: Reference) -> None:
    got = match_po(None, "V001", "B12", date(2026, 12, 1), ref)
    assert got.value is None and "no open order" in got.how


def test_cannot_infer_without_a_vendor(ref: Reference) -> None:
    assert match_po(None, None, "B01", date(2026, 12, 1), ref).value is None


# ----------------------------------------------------------------- lines
def test_single_order_line_needs_no_decision(ref: Reference) -> None:
    got = match_lines([{"description": "anything at all"}], "CT-2026-001", ref)
    assert got[0].po_line_id == "CT-2026-001:SRV-CLN"
    assert "single line" in got[0].how


def test_item_code_wins_when_present(ref: Reference) -> None:
    rows = ref.purchase_orders
    multi = rows.groupby(col("purchase_orders", "po_number")).size()
    po = next((p for p, n in multi.items() if n > 1), None)
    if po is None:
        pytest.skip("no multi-line order in the reference data")
    codes = rows[rows[col("purchase_orders", "po_number")] == po][col("purchase_orders", "item_code")]
    wanted = codes.iloc[1]
    got = match_lines([{"description": "irrelevant", "item_code": wanted}], po, ref)
    assert got[0].po_line_id == f"{po}:{wanted}"


def test_ambiguous_line_without_a_model_reports_candidates(ref: Reference) -> None:
    rows = ref.purchase_orders
    multi = rows.groupby(col("purchase_orders", "po_number")).size()
    po = next((p for p, n in multi.items() if n > 1), None)
    if po is None:
        pytest.skip("no multi-line order in the reference data")
    got = match_lines([{"description": "zzz unrelated zzz"}], po, ref, client=None)
    assert got[0].po_line_id is None and len(got[0].candidates) > 1


def test_model_may_only_choose_from_the_given_ids(ref: Reference) -> None:
    rows = ref.purchase_orders
    multi = rows.groupby(col("purchase_orders", "po_number")).size()
    po = next((p for p, n in multi.items() if n > 1), None)
    if po is None:
        pytest.skip("no multi-line order in the reference data")

    rogue = FakeLLMClient(replies=[LLMResponse(text=json.dumps(
        {"po_line_id": "PO-0000-0000:MADE-UP"}))])
    got = match_lines([{"description": "zzz unrelated zzz"}], po, ref, client=rogue)

    assert got[0].po_line_id is None          # an id not on the list is discarded
    assert "could not choose" in got[0].how


def test_model_choice_inside_the_list_is_accepted(ref: Reference) -> None:
    rows = ref.purchase_orders
    multi = rows.groupby(col("purchase_orders", "po_number")).size()
    po = next((p for p, n in multi.items() if n > 1), None)
    if po is None:
        pytest.skip("no multi-line order in the reference data")
    first = rows[rows[col("purchase_orders", "po_number")] == po]
    valid = f"{po}:{first.iloc[0][col('purchase_orders', 'item_code')]}"

    client = FakeLLMClient(replies=[LLMResponse(text=json.dumps({"po_line_id": valid}))])
    got = match_lines([{"description": "zzz unrelated zzz"}], po, ref, client=client)

    assert got[0].po_line_id == valid
    assert "UNTRUSTED" in client.calls[0]["system"] or "untrusted" in client.calls[0]["system"]


# ---------------------------------------------------------- confirmation
def test_confirmation_found_by_order(ref: Reference) -> None:
    got = match_confirmation("V001", "B01", "CT-2026-001", date(2026, 12, 1), ref)
    assert got.value == "BC-1101"


def test_emergency_confirmation_found_inside_the_date_window(ref: Reference) -> None:
    rows = ref.confirmations
    row = rows.iloc[0]
    when = date.fromisoformat(row[col("branch_confirmations", "confirmed_date")])
    got = match_confirmation(row[col("branch_confirmations", "vendor_id")],
                             row[col("branch_confirmations", "branch_id")],
                             None, when, ref, emergency=True)
    assert got.found and "within" in got.how


def test_confirmation_found_by_date_when_the_branch_logged_no_order(ref: Reference) -> None:
    """Regression: CTS-00879 quotes CT-2026-015, but BC-1127 confirms the same
    emergency call-out with a blank order number on the same day. Looking only
    for an order match reported the invoice as unconfirmed, which was a false
    NO_CONFIRMATION. policy.md 4.1 allows supplier + branch + date as well.
    """
    got = match_confirmation("V003", "B09", "CT-2026-015", date(2026, 11, 24), ref)
    assert got.value == "BC-1127"
    assert "within" in got.how


def test_no_confirmation_is_reported_not_invented(ref: Reference) -> None:
    got = match_confirmation("V001", "B12", "CT-2026-001", date(2026, 12, 1), ref)
    assert got.value is None and "no confirmation" in got.how


def test_confirmation_needs_a_supplier_and_a_branch(ref: Reference) -> None:
    assert match_confirmation(None, "B01", "CT-2026-001", date(2026, 12, 1), ref).value is None


# ------------------------------------------- identifying a line vs judging it
def test_an_overcharged_line_in_another_language_is_still_identified(ref: Reference) -> None:
    """Regression: the overcharge must not hide the line it is charged on.

    Order descriptions are English; invoices are Armenian and Russian. If a
    line can only be pinned by a price within 5% of the agreed one, then an
    invoice that overcharges cannot be matched - and PRICE_OVER_TOLERANCE
    silently degrades into UNLISTED_LINE, which is the wrong reason and lets
    the overcharge through as a vaguer complaint.
    """
    po = "PO-2026-0412"
    armenian_overcharge = {"description": "Կոնդենսատորի զտիչ", "unit_price": "9350"}
    got = match_lines([armenian_overcharge], po, ref)[0]
    assert got.po_line_id == "PO-2026-0412:FRG-FLT"
    assert "identification only" in got.how


def test_unit_and_quantity_identify_a_line_in_any_language(ref: Reference) -> None:
    """Units and numbers read the same in every script."""
    po = "PO-2026-0412"
    line = {"description": "Фильтр конденсатора", "unit": "pcs", "quantity": "2",
            "unit_price": "11900"}
    got = match_lines([line], po, ref)[0]
    assert got.po_line_id == "PO-2026-0412:FRG-FLT"
    assert "unit and quantity" in got.how


def test_a_line_that_is_on_no_order_is_still_unmatched(ref: Reference) -> None:
    """Widening identification must not start matching everything."""
    line = {"description": "Պատուհանների լվացում", "unit_price": "3000"}
    assert match_lines([line], "PO-2026-0412", ref)[0].po_line_id is None


def test_branch_comes_from_the_order_when_the_text_does_not_resolve(ref: Reference) -> None:
    """Regression: the alias table only knows spellings we have already seen.

    A Russian invoice writing the branch as "Кентрон" (transliteration) rather
    than "Центр" (translation) resolved to no branch, which lost the
    confirmation lookup and produced a false NO_CONFIRMATION. The order itself
    records the branch, and that is our own data rather than a guess.
    """
    got = match_invoice(
        supplier_name="ООО «Ажур Клининг»", supplier_tin="03012345",
        branch_text="Кентрон, ул. Абовяна 20", quoted_po="PO-2026-0501",
        invoice_date=date(2026, 12, 2), invoice_lines=[], ref=ref)
    assert got.branch.value == "B01"
    assert "taken from order" in got.branch.how
    assert got.confirmation.found          # which is what the fallback is for


def test_a_contract_covering_every_branch_does_not_name_one(ref: Reference) -> None:
    """ALL means all, so it cannot tell us which branch this invoice is for."""
    from arev_ap.match import branch_from_order
    rows = ref.purchase_orders
    every = rows[rows[col("purchase_orders", "branch_id")] == "ALL"]
    if every.empty:
        pytest.skip("no ALL-branch contract in the reference data")
    assert branch_from_order(every.iloc[0][col("purchase_orders", "po_number")], ref) is None


def test_every_branch_alias_still_resolves_to_its_own_branch() -> None:
    """The safety net for any change to branch scoring."""
    from arev_ap.match import BRANCH_ALIASES, match_branch
    wrong = [(bid, alias, match_branch(f"Branch: {alias}, Yerevan").value)
             for bid, aliases in BRANCH_ALIASES.items() for alias in aliases
             if match_branch(f"Branch: {alias}, Yerevan").value != bid]
    assert wrong == []


def test_a_place_that_is_not_a_branch_does_not_fuzzy_match_one() -> None:
    """Regression: a short alias scored ~100 against any longer similar word.

    `partial_ratio` takes the best-matching *substring*, so the four-letter
    alias "Ավան" scored 86/100 against "Վանաձոր" - a town with no branch in it
    - and the confirmation lookup went to the wrong branch. The fuzzy pass now
    compares an alias against same-sized pieces of the line.
    """
    from arev_ap.match import match_branch
    for text in ["Վանաձոր, Տիգրան Մեծի 5", "Gyumri, Abovyan 3", "Branch: Sevan",
                 "Ashtarak 12", "Վաղարշապատ", "Dilijan"]:
        assert match_branch(text).value is None, text


def test_a_misspelt_branch_still_resolves() -> None:
    """Rejecting Vanadzor must not cost us tolerance for a real OCR slip."""
    from arev_ap.match import match_branch
    assert match_branch("Shengavlt").value == "B06"
    assert match_branch("Կենտրոև, Աբովյան 20").value == "B01"
    assert match_branch("NorNork, Gai 15").value == "B08"
