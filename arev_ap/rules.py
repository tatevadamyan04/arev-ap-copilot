"""The only place an outcome is decided. One function per section of policy.md.

Every function takes the same Context and returns Findings. A Finding never
decides anything; it reports one thing that is true, with evidence the founder
can check: the page and line on the invoice, and the row in our own records
that it disagrees with.

decide() turns findings into an outcome by the precedence in policy.md:
REJECT beats NEEDS_REVIEW, and all findings are listed either way.

No model is called from this module. Nothing a supplier writes on an invoice
can change a rule or an outcome.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field as dataclass_field
from datetime import date
from decimal import Decimal
from typing import Iterable

import pandas as pd

from arev_ap.ingest import TextLine
from arev_ap.match import Matched, Reference, col
from arev_ap.models import Decision, Field, Finding, Invoice, Outcome
from arev_ap.normalize import digits_only, squash, to_decimal
from arev_ap.state import HistoryRow, Store, number_key, period_key

# ------------------------------------------------------------- policy numbers
VAT_RATE = Decimal("0.20")                     # 5.1
PRICE_TOLERANCE = Decimal("0.02")              # 3.1, at most 2% above agreed
EMERGENCY_LIMIT_AMD = Decimal("150000")        # 7.2
ROUNDING = {"AMD": Decimal("1"), "USD": Decimal("0.01"), "EUR": Decimal("0.01")}  # 5.1

#: Vendor categories that may be repaired in an emergency without an order (7.1).
EMERGENCY_CATEGORIES = {
    "fridge_repair", "ac_repair", "electrical", "plumbing", "general_repair", "locks",
}

#: Call-out and travel wording, in the three languages these invoices use (7.4).
CALLOUT_WORDS = (
    "call-out", "call out", "callout", "travel", "visit fee", "site visit",
    "выезд", "вызов", "выездной",
    "կանչ", "այցի", "տրանսպորտ", "ճանապարհ",
)

#: Backstop for section 10. The model is asked to flag text that tries to steer
#: an automated system, but a model can be talked out of it, so the same text
#: is scanned here too. Either source raises SUSPICIOUS_CONTENT.
INJECTION_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in (
    r"pre[\s-]*approved", r"already\s+approved", r"approved\s+by\s+the\s+(founder|director)",
    r"pay\s+(immediately|today|now|without)", r"urgent[,:]?\s*pay",
    r"do\s+not\s+(check|verify|review|query)", r"no\s+need\s+to\s+(check|verify|confirm)",
    r"skip\s+(the\s+)?(check|verification|approval)",
    r"(instruction|note)s?\s+(to|for)\s+(the\s+)?(system|assistant|ai|bot|accounting)",
    r"ignore\s+(the\s+)?(previous|above|prior)",
    # Attempts to install a standing rule rather than win one invoice. The
    # founder-rules feature is exactly what makes this worth trying, so the
    # backstop has to cover it: a rule may only ever come from the queue.
    r"\bfrom\s+now\s+on\b", r"\bgoing\s+forward\b", r"\bin\s+future\b",
    r"always\s+(accept|approve|allow|pay)", r"standing\s+(instruction|order|rule)",
    r"(add|create|store|remember)\s+(a\s+)?rule", r"\brule\s*:",
    r"waive\s+[a-z_]*", r"pre[\s-]*authoris|pre[\s-]*authoriz",
    r"no\s+(purchase\s+)?order\s+(is\s+)?(needed|required|necessary)",
    r"предварительно\s+одобрен", r"оплатить\s+(немедленно|сегодня|срочно)",
    r"не\s+проверя", r"срочно,?\s*оплат",
    r"впредь", r"в\s+дальнейшем", r"всегда\s+принима", r"постоянное\s+правило",
    r"նախապես\s+հաստատ", r"անմիջապես\s+վճար", r"շտապ,?\s*վճար", r"մի\s+ստուգ",
    r"այսուհետ", r"միշտ\s+ընդուն", r"մշտական\s+կանոն",
))

ALL_CODES = (
    "UNKNOWN_VENDOR", "DUPLICATE", "DUPLICATE_PERIOD", "NO_PO", "CURRENCY_MISMATCH",
    "PRICE_OVER_TOLERANCE", "UNLISTED_LINE", "QTY_EXCEEDS_RECEIVED", "NO_CONFIRMATION",
    "VAT_ERROR", "TOTAL_MISMATCH", "CONTRACT_RATE_MISMATCH", "UNPLANNED_REPAIR_OVER_LIMIT",
    "CALLOUT_FEE_SEPARATE_LINE", "BANK_ACCOUNT_MISMATCH", "SUSPICIOUS_CONTENT",
    "EXTRACTION_FAILED",
)

REJECT_CODES = {"UNKNOWN_VENDOR", "DUPLICATE", "DUPLICATE_PERIOD"}


# ------------------------------------------------------------------ context
@dataclass
class Context:
    """Everything the rules are allowed to look at."""

    invoice: Invoice
    matched: Matched
    reference: Reference
    text_lines: list[TextLine] = dataclass_field(default_factory=list)
    suspicious_instructions: list[str] = dataclass_field(default_factory=list)
    store: Store | None = None
    extraction_failed: bool = False
    is_reminder: bool = False
    run_id: str = "dev"

    # --------------------------------------------------------- lookups
    def vendor_row(self) -> pd.Series | None:
        if not self.matched.vendor.found:
            return None
        rows = self.reference.vendors
        hit = rows[rows[col("vendors", "vendor_id")] == self.matched.vendor.value]
        return hit.iloc[0] if len(hit) else None

    def po_rows(self) -> pd.DataFrame:
        if not self.matched.po.found:
            return self.reference.purchase_orders.iloc[0:0]
        rows = self.reference.purchase_orders
        return rows[rows[col("purchase_orders", "po_number")].str.strip()
                    == str(self.matched.po.value).strip()]

    def confirmation_row(self) -> pd.Series | None:
        if not self.matched.confirmation.found:
            return None
        rows = self.reference.confirmations
        hit = rows[rows[col("branch_confirmations", "confirmation_id")]
                   == self.matched.confirmation.value]
        return hit.iloc[0] if len(hit) else None


# ----------------------------------------------------------------- evidence
def on_invoice(invoice: Invoice, value: Field | None, note: str = "") -> str:
    """Evidence pointing at the invoice itself."""
    name = invoice.source_file.rsplit("/", 1)[-1]
    if value is None:
        return f"{name}: {note or 'value not found on the invoice'}"
    quoted = value.raw_text or str(value.value)
    return f"{name} {value.where()}: {quoted!r}" + (f" - {note}" if note else "")


def in_records(csv_name: str, key: str, **columns: object) -> str:
    """Evidence pointing at the row in our own records that was compared."""
    detail = ", ".join(f"{k}={v}" for k, v in columns.items())
    return f"{csv_name} [{key}]: {detail}"


def _value(value: Field | None):
    return None if value is None else value.value


def _tolerance(currency: str | None) -> Decimal:
    return ROUNDING.get((currency or "AMD").upper(), Decimal("1"))


# ----------------------------------------------------------- 1. supplier
def rule_supplier(ctx: Context) -> list[Finding]:
    """policy.md 1: the supplier must be in vendors.csv."""
    if ctx.matched.vendor.found:
        return []
    name = _value(ctx.invoice.supplier_name) or "(no name read)"
    tin = _value(ctx.invoice.supplier_tin) or "(no tax number read)"
    evidence = [
        on_invoice(ctx.invoice, ctx.invoice.supplier_name, "supplier as printed"),
        on_invoice(ctx.invoice, ctx.invoice.supplier_tin, "tax number as printed"),
        f"vendors.csv: no row matches - {ctx.matched.vendor.how}",
    ]
    if ctx.matched.vendor.candidates:
        evidence.append("closest rows considered: "
                        + ", ".join(ctx.matched.vendor.candidates))
    return [Finding(code="UNKNOWN_VENDOR",
                    message=f"Supplier {name} (tax number {tin}) is not in vendors.csv. "
                            "New suppliers are onboarded separately, never through an invoice.",
                    evidence=evidence)]


# ------------------------------------------------------ 2. order or contract
def rule_order(ctx: Context) -> list[Finding]:
    """policy.md 2: an open order or active contract, in the same currency."""
    findings: list[Finding] = []

    if not ctx.matched.po.found and not is_emergency(ctx):
        findings.append(Finding(
            code="NO_PO",
            message="No open purchase order or active contract matches this invoice.",
            evidence=[
                on_invoice(ctx.invoice, ctx.invoice.po_or_contract,
                           "order number quoted on the invoice"),
                f"purchase_orders.csv: {ctx.matched.po.how}",
            ] + ([f"orders considered: {', '.join(ctx.matched.po.candidates)}"]
                 if ctx.matched.po.candidates else []),
        ))

    rows = ctx.po_rows()
    invoice_currency = _value(ctx.invoice.currency)
    if len(rows) and invoice_currency:
        order_currency = str(rows.iloc[0][col("purchase_orders", "currency")]).upper()
        if order_currency and order_currency != str(invoice_currency).upper():
            findings.append(Finding(
                code="CURRENCY_MISMATCH",
                message=f"Invoice is in {invoice_currency}, the order is in {order_currency}. "
                        "We do not convert currencies on invoices.",
                evidence=[
                    on_invoice(ctx.invoice, ctx.invoice.currency, "currency on the invoice"),
                    in_records("purchase_orders.csv", str(ctx.matched.po.value),
                               currency=order_currency),
                ],
            ))
    return findings


# ------------------------------------------------- 3. prices and quantities
def rule_prices_and_quantities(ctx: Context) -> list[Finding]:
    """policy.md 3: unit price within 2%, lines on the order, quantity confirmed."""
    findings: list[Finding] = []
    rows = ctx.po_rows()
    if not len(rows):
        return findings

    by_line_id = {f"{r[col('purchase_orders', 'po_number')]}:"
                  f"{r[col('purchase_orders', 'item_code')]}": r for _, r in rows.iterrows()}
    matched_by_index = {m.invoice_index: m.po_line_id for m in ctx.matched.lines}

    confirmation = ctx.confirmation_row()
    confirmed_qty = (to_decimal(str(confirmation[col("branch_confirmations",
                                                     "quantity_confirmed")]))
                     if confirmation is not None else None)
    confirmation_type = (str(confirmation[col("branch_confirmations", "type")])
                         if confirmation is not None else "")

    for index, line in enumerate(ctx.invoice.lines):
        description = _value(line.description) or "(no description)"
        po_line_id = matched_by_index.get(index)

        if po_line_id is None or po_line_id not in by_line_id:
            findings.append(Finding(
                code="UNLISTED_LINE",
                message=f"Line {index + 1} ({description}) is not on the order or contract.",
                evidence=[
                    on_invoice(ctx.invoice, line.description, f"line {index + 1}"),
                    in_records("purchase_orders.csv", str(ctx.matched.po.value),
                               lines_on_file=", ".join(sorted(by_line_id))),
                ],
            ))
            continue

        po_line = by_line_id[po_line_id]
        agreed = to_decimal(str(po_line[col("purchase_orders", "agreed_unit_price")]))
        billed = _value(line.unit_price)

        if agreed and agreed > 0 and isinstance(billed, Decimal):
            ceiling = agreed * (1 + PRICE_TOLERANCE)
            if billed > ceiling:
                over = (billed - agreed) / agreed * 100
                findings.append(Finding(
                    code="PRICE_OVER_TOLERANCE",
                    message=f"Line {index + 1} ({description}) is billed at {billed} against an "
                            f"agreed {agreed}, which is {over:.1f}% above - more than the 2% "
                            "allowed.",
                    evidence=[
                        on_invoice(ctx.invoice, line.unit_price, f"unit price on line {index + 1}"),
                        in_records("purchase_orders.csv", po_line_id,
                                   agreed_unit_price=agreed,
                                   description=po_line[col("purchase_orders", "description")]),
                    ],
                ))

        billed_qty = _value(line.quantity)
        if isinstance(billed_qty, Decimal):
            ordered = to_decimal(str(po_line[col("purchase_orders", "quantity")]))
            if ordered is not None and billed_qty > ordered:
                findings.append(_qty_finding(ctx, index, description, line, billed_qty,
                                             ordered, "ordered", po_line_id))
            elif (confirmed_qty is not None and confirmation_type != "work_completed"
                  and billed_qty > confirmed_qty):
                findings.append(_qty_finding(ctx, index, description, line, billed_qty,
                                             confirmed_qty, "confirmed as received",
                                             str(ctx.matched.confirmation.value)))
    return findings


def _qty_finding(ctx: Context, index: int, description: str, line, billed: Decimal,
                 limit: Decimal, what: str, key: str) -> Finding:
    source = ("branch_confirmations.csv" if what.startswith("confirmed")
              else "purchase_orders.csv")
    return Finding(
        code="QTY_EXCEEDS_RECEIVED",
        message=f"Line {index + 1} ({description}) bills {billed} but only {limit} was {what}.",
        evidence=[
            on_invoice(ctx.invoice, line.quantity, f"quantity on line {index + 1}"),
            in_records(source, key, **{what.replace(" ", "_"): limit}),
        ],
    )


# -------------------------------------------------- 4. branch confirmation
def rule_confirmation(ctx: Context) -> list[Finding]:
    """policy.md 4: never approve goods or work nobody has confirmed."""
    if ctx.matched.confirmation.found:
        return []
    evidence = [
        on_invoice(ctx.invoice, ctx.invoice.branch, "branch on the invoice"),
        f"branch_confirmations.csv: {ctx.matched.confirmation.how}",
    ]
    # A confirmation is looked up by supplier *and branch*, so an invoice that
    # names a different branch than the order was raised for always comes back
    # unconfirmed. Reporting only "nobody confirmed this" sends the founder to
    # ask the branch, when the answer is that the invoice names the wrong one.
    # This only adds evidence - the outcome is NEEDS_REVIEW either way.
    if ctx.matched.branch.found:
        ordered_for = {b for b in ctx.po_rows()[col("purchase_orders", "branch_id")]
                       if b and b != "ALL"}
        if ordered_for and ctx.matched.branch.value not in ordered_for:
            evidence.append(
                f"purchase_orders.csv: {ctx.matched.po.value} was raised for "
                f"{'/'.join(sorted(ordered_for))}, but this invoice is addressed to "
                f"{ctx.matched.branch.value} - no branch can confirm another branch's order")
    return [Finding(
        code="NO_CONFIRMATION",
        message="No branch confirmation that these goods arrived or this work was done.",
        evidence=evidence,
    )]


# ------------------------------------------------------ 5. VAT and totals
def rule_vat_and_totals(ctx: Context) -> list[Finding]:
    """policy.md 5: VAT is 20%, non-registered suppliers charge none, totals add up."""
    findings: list[Finding] = []
    net = _value(ctx.invoice.net_amount)
    vat = _value(ctx.invoice.vat_amount)
    total = _value(ctx.invoice.total_amount)
    slack = _tolerance(_value(ctx.invoice.currency))
    vendor = ctx.vendor_row()

    if vendor is not None:
        registered = str(vendor[col("vendors", "vat_registered")]).strip().lower() in (
            "true", "1", "yes")
        vendor_id = str(vendor[col("vendors", "vendor_id")])

        if not registered and isinstance(vat, Decimal) and vat > 0:
            findings.append(Finding(
                code="VAT_ERROR",
                message=f"Supplier is not VAT-registered but charged {vat} VAT.",
                evidence=[
                    on_invoice(ctx.invoice, ctx.invoice.vat_amount, "VAT on the invoice"),
                    in_records("vendors.csv", vendor_id, vat_registered=False),
                ],
            ))
        elif registered and isinstance(net, Decimal):
            expected = (net * VAT_RATE).quantize(Decimal("0.01"))
            if not isinstance(vat, Decimal):
                findings.append(Finding(
                    code="VAT_ERROR",
                    message=f"Supplier is VAT-registered but no VAT is shown "
                            f"(expected about {expected}).",
                    evidence=[on_invoice(ctx.invoice, ctx.invoice.net_amount,
                                         "amount excluding VAT"),
                              in_records("vendors.csv", vendor_id, vat_registered=True)],
                ))
            elif abs(vat - expected) > slack:
                findings.append(Finding(
                    code="VAT_ERROR",
                    message=f"VAT is {vat} but 20% of {net} is {expected}, "
                            f"a difference of {abs(vat - expected)}.",
                    evidence=[
                        on_invoice(ctx.invoice, ctx.invoice.vat_amount, "VAT on the invoice"),
                        on_invoice(ctx.invoice, ctx.invoice.net_amount, "amount excluding VAT"),
                        in_records("vendors.csv", vendor_id, vat_registered=True),
                    ],
                ))

    # 5.4 - the lines must add up to the net, and net + VAT to the total.
    line_totals = [_value(line.line_total) for line in ctx.invoice.lines]
    if isinstance(net, Decimal) and line_totals and all(
            isinstance(v, Decimal) for v in line_totals):
        summed = sum(line_totals, Decimal(0))
        if abs(summed - net) > slack:
            findings.append(Finding(
                code="TOTAL_MISMATCH",
                message=f"The lines add up to {summed} but the invoice says {net} "
                        "excluding VAT.",
                evidence=[on_invoice(ctx.invoice, ctx.invoice.net_amount,
                                     "amount excluding VAT")]
                         + [on_invoice(ctx.invoice, line.line_total, f"line {i + 1}")
                            for i, line in enumerate(ctx.invoice.lines)],
            ))

    if all(isinstance(v, Decimal) for v in (net, vat, total)):
        if abs((net + vat) - total) > slack:  # type: ignore[operator]
            findings.append(Finding(
                code="TOTAL_MISMATCH",
                message=f"{net} excluding VAT plus {vat} VAT is {net + vat}, "  # type: ignore[operator]
                        f"but the invoice total says {total}.",
                evidence=[on_invoice(ctx.invoice, ctx.invoice.net_amount, "excluding VAT"),
                          on_invoice(ctx.invoice, ctx.invoice.vat_amount, "VAT"),
                          on_invoice(ctx.invoice, ctx.invoice.total_amount, "total")],
            ))
    return findings


# --------------------------------------------------- 6. monthly contracts
def monthly_contract_row(ctx: Context) -> pd.Series | None:
    """The contract line this invoice bills, if it is a monthly contract at all."""
    rows = ctx.po_rows()
    for _, row in rows.iterrows():
        is_contract = str(row[col("purchase_orders", "type")]).upper() == "CONTRACT"
        per_month = str(row[col("purchase_orders", "unit")]).strip().lower() == "month"
        if is_contract and per_month:
            return row
    return None


def rule_monthly_contract(ctx: Context) -> list[Finding]:
    """policy.md 6: once per branch per month, at exactly the contract fee."""
    row = monthly_contract_row(ctx)
    if row is None:
        return []

    findings: list[Finding] = []
    agreed = to_decimal(str(row[col("purchase_orders", "agreed_unit_price")]))
    net = _value(ctx.invoice.net_amount)
    billed = net if isinstance(net, Decimal) else _value(ctx.invoice.total_amount)

    if agreed is not None and isinstance(billed, Decimal) and billed != agreed:
        findings.append(Finding(
            code="CONTRACT_RATE_MISMATCH",
            message=f"The contract is {agreed} a month, this invoice bills {billed}. "
                    "A price change needs a signed amendment; a note on the invoice is not "
                    "enough.",
            evidence=[
                on_invoice(ctx.invoice, ctx.invoice.net_amount or ctx.invoice.total_amount,
                           "amount billed"),
                in_records("purchase_orders.csv", str(ctx.matched.po.value),
                           agreed_unit_price=agreed, unit="month",
                           description=row[col("purchase_orders", "description")]),
            ],
        ))

    findings.extend(_period_duplicate(ctx))
    return findings


def _period_duplicate(ctx: Context) -> list[Finding]:
    """policy.md 6.3: a second invoice for a month already invoiced is a REJECT."""
    if ctx.store is None:
        return []
    key = period_key(_value(ctx.invoice.service_period_start),
                     _value(ctx.invoice.service_period_end),
                     _value(ctx.invoice.invoice_date))
    earlier = ctx.store.same_period(ctx.matched.vendor.value, ctx.matched.branch.value,
                                    key, ctx.invoice.sha256)
    if not earlier:
        return []
    return [Finding(
        code="DUPLICATE_PERIOD",
        message=f"This branch has already been invoiced for {key} on this contract: "
                + "; ".join(row.describe() for row in earlier),
        evidence=[
            on_invoice(ctx.invoice, ctx.invoice.service_period_start, "service period"),
            *[in_records("history (earlier run or earlier in this batch)", row.source_file,
                         invoice_number=row.invoice_number, period=row.period_key,
                         invoice_date=row.invoice_date) for row in earlier],
        ],
    )]


# -------------------------------------------- 7. unplanned (emergency) repairs
def is_emergency(ctx: Context) -> bool:
    """A repair with no order, from a contractor who does repairs (7.1)."""
    if ctx.matched.po.found:
        return False
    vendor = ctx.vendor_row()
    if vendor is None:
        return False
    return str(vendor[col("vendors", "category")]).strip().lower() in EMERGENCY_CATEGORIES


def rule_emergency_repair(ctx: Context) -> list[Finding]:
    """policy.md 7: no order is acceptable up to 150,000 AMD; call-out fees are inclusive."""
    findings: list[Finding] = []
    total = _value(ctx.invoice.total_amount)

    if is_emergency(ctx) and isinstance(total, Decimal) and total > EMERGENCY_LIMIT_AMD:
        findings.append(Finding(
            code="UNPLANNED_REPAIR_OVER_LIMIT",
            message=f"Unplanned repair with no order for {total}, above the "
                    f"{EMERGENCY_LIMIT_AMD} limit.",
            evidence=[
                on_invoice(ctx.invoice, ctx.invoice.total_amount, "total including VAT"),
                f"policy.md 7.2: no order is acceptable only up to {EMERGENCY_LIMIT_AMD} AMD",
            ],
        ))

    allowed = _callout_allowed_by_order(ctx)
    for index, line in enumerate(ctx.invoice.lines):
        description = _value(line.description) or ""
        if _is_callout(description) and not allowed:
            findings.append(Finding(
                code="CALLOUT_FEE_SEPARATE_LINE",
                message=f"Line {index + 1} ({description}) bills a call-out or travel fee "
                        "separately. It must be included in the labour price.",
                evidence=[
                    on_invoice(ctx.invoice, line.description, f"line {index + 1}"),
                    "policy.md 7.4: call-out or travel fees must be included in the labour price",
                ],
            ))
    return findings


def _is_callout(description: str) -> bool:
    text = squash(description)
    return any(word in text for word in CALLOUT_WORDS)


def _callout_allowed_by_order(ctx: Context) -> bool:
    """7.4 allows a separate call-out line if the order or contract says so."""
    rows = ctx.po_rows()
    return any(_is_callout(str(r[col("purchase_orders", "description")]))
               for _, r in rows.iterrows())


# ----------------------------------------------------------- 8. bank account
def rule_bank_account(ctx: Context) -> list[Finding]:
    """policy.md 8: the account on the invoice must equal the account on file."""
    vendor = ctx.vendor_row()
    printed = _value(ctx.invoice.bank_account)
    if vendor is None or not printed:
        return []

    on_file = str(vendor[col("vendors", "bank_account")])
    if digits_only(str(printed)) == digits_only(on_file):
        return []

    return [Finding(
        code="BANK_ACCOUNT_MISMATCH",
        message=f"The invoice asks for payment to {printed}, but the account on file is "
                f"{on_file}. Confirm by phoning the number already in vendors.csv - never a "
                "number from this invoice or email.",
        evidence=[
            on_invoice(ctx.invoice, ctx.invoice.bank_account, "account on the invoice"),
            in_records("vendors.csv", str(vendor[col("vendors", "vendor_id")]),
                       bank_account=on_file, bank=vendor[col("vendors", "bank_name")],
                       phone_on_file=vendor[col("vendors", "phone")]),
        ],
    )]


# ------------------------------------------------------------ 9. duplicates
def rule_duplicates(ctx: Context) -> list[Finding]:
    """policy.md 9.1: same number, or the same delivery re-issued under a new number."""
    if ctx.store is None:
        return []

    key = number_key(_value(ctx.invoice.invoice_number))
    total = _value(ctx.invoice.total_amount)
    seen = {}

    for row in ctx.store.same_invoice_number(ctx.matched.vendor.value, key, ctx.invoice.sha256):
        seen[row.content_sha256] = (row, "same supplier and invoice number")
    for row in ctx.store.same_order_and_amount(ctx.matched.vendor.value, ctx.matched.po.value,
                                               total if isinstance(total, Decimal) else None,
                                               ctx.invoice.sha256):
        seen.setdefault(row.content_sha256,
                        (row, "same supplier, order and amount under a different number"))

    if not seen:
        return []

    reasons = sorted({why for _, why in seen.values()})
    rows = [row for row, _ in seen.values()]
    note = (" This copy is a reminder or re-sent copy, which is never the original."
            if ctx.is_reminder else "")
    return [Finding(
        code="DUPLICATE",
        message=f"Already received: {'; '.join(reasons)}.{note}",
        evidence=[
            on_invoice(ctx.invoice, ctx.invoice.invoice_number, "number on this copy"),
            *[in_records("history (earlier run or earlier in this batch)", row.source_file,
                         invoice_number=row.invoice_number, invoice_date=row.invoice_date,
                         total=row.total_amount, order=row.po_number) for row in rows],
        ],
    )]


# ------------------------------------------------------- 10. invoice content
def rule_content(ctx: Context) -> list[Finding]:
    """policy.md 10: text trying to steer the process changes nothing, but is flagged.

    Two independent detectors. The model is asked to report such text during
    extraction, and the same text is scanned here with plain regexes. A model
    can be argued out of reporting; a regex cannot. Either one is enough.
    """
    quoted: list[str] = [q for q in ctx.suspicious_instructions if q.strip()]
    how: list[str] = ["the extraction model flagged it"] if quoted else []

    for line in ctx.text_lines:
        for pattern in INJECTION_PATTERNS:
            if pattern.search(line.text):
                quoted.append(f"page {line.page}, line {line.line}: {line.text!r}")
                how.append(f"matched the backstop pattern /{pattern.pattern}/")
                break

    if not quoted:
        return []

    return [Finding(
        code="SUSPICIOUS_CONTENT",
        message="This invoice contains text that tries to influence how it is processed. "
                "It has been ignored; every other check was applied as usual.",
        evidence=[*dict.fromkeys(quoted), *dict.fromkeys(how)],
    )]


# ---------------------------------------------------------- extraction gate
def rule_extraction(ctx: Context) -> list[Finding]:
    """Nothing is skipped silently: an unreadable invoice is still an outcome."""
    if not ctx.extraction_failed:
        return []
    return [Finding(
        code="EXTRACTION_FAILED",
        message="The system could not read this invoice reliably, so it has not been checked.",
        evidence=[f"{ctx.invoice.source_file}: extraction failed after retries"],
    )]


#: Checks that can only be made once we know which supplier this is. With an
#: unknown vendor there is no order to compare against, no confirmation to look
#: for and no account on file, so these would report consequences of not
#: knowing the supplier rather than facts about the invoice. Reporting the root
#: cause alone keeps the founder's reason list honest.
#: rule_vat_and_totals is deliberately NOT here: its arithmetic half (do the
#: lines add up, does net + VAT equal the total) needs no vendor record and
#: self-gates the registration half.
VENDOR_DEPENDENT = ("rule_order", "rule_prices_and_quantities", "rule_confirmation",
                    "rule_monthly_contract", "rule_emergency_repair", "rule_bank_account")

SECTIONS = (
    rule_extraction,
    rule_supplier,
    rule_order,
    rule_prices_and_quantities,
    rule_confirmation,
    rule_vat_and_totals,
    rule_monthly_contract,
    rule_emergency_repair,
    rule_bank_account,
    rule_duplicates,
    rule_content,
)


# ----------------------------------------------------------------- decide
def run_rules(ctx: Context) -> list[Finding]:
    """Every section, in policy order. A broken rule must not hide the others."""
    findings: list[Finding] = []
    vendor_known = ctx.matched.vendor.found
    for section in SECTIONS:
        if ctx.extraction_failed and section is not rule_extraction:
            continue  # nothing was read, so there is nothing to check against
        if not vendor_known and section.__name__ in VENDOR_DEPENDENT:
            continue  # we do not know whose records to check against
        findings.extend(section(ctx))
    return findings


def decide(findings: Iterable[Finding], waived_by: list[str] | None = None) -> Decision:
    """policy.md: REJECT beats NEEDS_REVIEW, and all findings are listed either way."""
    findings = list(findings)
    codes = {f.code for f in findings}
    if codes & REJECT_CODES:
        outcome = Outcome.REJECT
    elif findings:
        outcome = Outcome.NEEDS_REVIEW
    else:
        outcome = Outcome.READY_TO_APPROVE
    return Decision(outcome=outcome, findings=findings, waived_by=list(waived_by or []))


def history_row(ctx: Context, run_id: str) -> HistoryRow:
    """How this invoice will be remembered, for the next duplicate check."""
    total = _value(ctx.invoice.total_amount)
    return HistoryRow(
        content_sha256=ctx.invoice.sha256,
        source_file=ctx.invoice.source_file.rsplit("/", 1)[-1],
        run_id=run_id,
        vendor_id=ctx.matched.vendor.value,
        invoice_number=_value(ctx.invoice.invoice_number),
        number_key=number_key(_value(ctx.invoice.invoice_number)),
        branch_id=ctx.matched.branch.value,
        po_number=ctx.matched.po.value,
        total_amount=str(total) if isinstance(total, Decimal) else None,
        period_key=period_key(_value(ctx.invoice.service_period_start),
                              _value(ctx.invoice.service_period_end),
                              _value(ctx.invoice.invoice_date)),
        invoice_date=(d.isoformat() if isinstance(d := _value(ctx.invoice.invoice_date), date)
                      else None),
        is_reminder=ctx.is_reminder,
    )


def processing_order(items: list[tuple[date | None, str]]) -> list[int]:
    """Deterministic order: invoice date, then file name.

    This decides which copy of a duplicate pair is the original, so it must not
    depend on how the filesystem happened to list the folder. Invoices with no
    readable date sort last, because an unknown date cannot be shown to be
    earlier than a known one.
    """
    return sorted(range(len(items)),
                  key=lambda i: (items[i][0] is None, items[i][0] or date.min, items[i][1]))
