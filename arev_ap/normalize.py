"""Turn the strings printed on an invoice into values we can compare.

extract.py copies text exactly as printed and refuses to calculate. This is
where "264 000,00" becomes Decimal("264000.00") and "01.12.2026" becomes a
date. Everything here is deterministic and testable without a model.

Money is Decimal. Nothing here ever produces a float.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation

#: Separators that can appear inside a printed number.
_SEPARATORS = ",."
_SPACES = "     \t"


def squash(text: str) -> str:
    """Casefolded, accent-normalised, whitespace-collapsed - for comparing names."""
    normalised = unicodedata.normalize("NFKC", text or "").casefold()
    normalised = re.sub(r"[«»\"'`‘’“”]", " ", normalised)
    return re.sub(r"\s+", " ", normalised).strip()


def digits_only(text: str | None) -> str:
    """Just the digits, for tax numbers and bank accounts."""
    return re.sub(r"\D", "", text or "")


#: Company-form words, in the three languages these invoices use. They carry no
#: identifying information and every supplier has one.
LEGAL_FORMS_ASCII = ("llc", "ltd", "inc", "jsc", "cjsc", "ооо", "оао", "зао", "ип", "чп")
LEGAL_FORMS_OTHER = ("սպը", "ա/ձ", "փբը", "բբը", "sole proprietor")

#: A bracketed group holding a long number is a registration or tax number
#: printed after the name, e.g. "CoolTech Service LLC (TIN 02234567)". Inner
#: brackets are allowed because invoices really do write "(ИНН (ՀՎՀՀ) 01567890)".
_REGISTRATION_IN_BRACKETS = re.compile(r"\((?:[^()]|\([^()]*\))*\d{5,}(?:[^()]|\([^()]*\))*\)")


def core_name(text: str | None) -> str:
    """A company name with the legal form removed, for fuzzy comparison.

    "FastFix Service LLC" and "ArmPack LLC" score 86/100 against each other
    on the strength of the shared "LLC" alone - high enough to mistake a
    supplier we have never heard of for one we pay regularly. Comparing
    "fastfix service" against "armpack" instead drops that to 67. The legal
    form is noise, and every name has one.
    """
    squashed = squash(_REGISTRATION_IN_BRACKETS.sub(" ", text or ""))
    for form in LEGAL_FORMS_OTHER:
        squashed = squashed.replace(form, " ")
    for form in LEGAL_FORMS_ASCII:
        squashed = re.sub(rf"(?<![^\W\d_]){re.escape(form)}(?![^\W\d_])", " ", squashed)
    stripped = re.sub(r"\s+", " ", squashed).strip(" .,-—–")
    return stripped or squashed.strip() or squash(text or "")


# ----------------------------------------------------------------- numbers
def to_decimal(text: str | None) -> Decimal | None:
    """Parse a printed amount. Returns None if there is no number in it.

    Handles the three shapes that actually appear on these invoices:
        "264 000"      -> 264000      (space as thousands separator)
        "264 000,00"   -> 264000.00   (comma as decimal separator)
        "264,000.00"   -> 264000.00   (comma as thousands separator)
    A separator followed by exactly three digits is a thousands separator;
    one followed by one or two digits is the decimal point. That rule is the
    whole trick, and it is why "264,000" is 264000 and "0,5" is 0.5.
    """
    if text is None:
        return None

    cleaned = unicodedata.normalize("NFKC", text)
    for space in _SPACES:
        cleaned = cleaned.replace(space, "")

    match = re.search(r"-?\d[\d,.]*", cleaned)
    if not match:
        return None
    number = match.group(0).rstrip(_SEPARATORS)

    positions = [i for i, ch in enumerate(number) if ch in _SEPARATORS]
    if positions:
        last = positions[-1]
        after = len(number) - last - 1
        if after in (1, 2):  # the last separator is the decimal point
            whole = re.sub(r"[,.]", "", number[:last])
            number = f"{whole}.{number[last + 1:]}"
        else:  # every separator groups thousands
            number = re.sub(r"[,.]", "", number)

    try:
        return Decimal(number)
    except InvalidOperation:
        return None


# ------------------------------------------------------------------- dates
_DATE_PATTERNS = (
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), ("y", "m", "d")),
    (re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b"), ("d", "m", "y")),
    (re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{2})\b"), ("d", "m", "yy")),
)


def to_date(text: str | None) -> date | None:
    """Parse a printed date. Day comes first: these are Armenian invoices.

    dd.mm.yyyy, dd/mm/yyyy, dd-mm-yyyy and ISO yyyy-mm-dd are all understood.
    An impossible date (13th month, 32nd day) returns None rather than a guess.
    """
    if not text:
        return None
    for pattern, order in _DATE_PATTERNS:
        found = pattern.search(text)
        if not found:
            continue
        parts = dict(zip(order, (int(g) for g in found.groups())))
        year = parts.get("y") or 2000 + parts["yy"]
        try:
            return date(year, parts["m"], parts["d"])
        except ValueError:
            return None
    return None


# --------------------------------------------------------------- currency
#: Printed currency wording in the three languages these invoices use.
CURRENCY_WORDS: dict[str, tuple[str, ...]] = {
    "AMD": ("amd", "֏", "դրամ", "դր.", "հհ դրամ", "драм", "драмов", "драма",
            "dram", "dramov"),
    "USD": ("usd", "$", "դոլար", "ԱՄՆ դոլար".casefold(), "доллар", "долларов",
            "дол.", "dollar"),
    "EUR": ("eur", "€", "եվրո", "евро", "euro"),
}


def to_currency(text: str | None) -> str | None:
    """Map printed currency wording in hy/ru/en onto a three-letter code."""
    if not text:
        return None
    haystack = squash(text)
    best: tuple[int, str] | None = None
    for code, words in CURRENCY_WORDS.items():
        if code.casefold() in haystack:
            return code
        for word in words:
            if word in haystack and (best is None or len(word) > best[0]):
                best = (len(word), code)
    return best[1] if best else None


# ------------------------------------------------------------------ amounts
def to_money(text: str | None) -> tuple[Decimal | None, str | None]:
    """Split a printed amount into its number and its currency.

    "98,400 AMD" -> (Decimal('98400'), 'AMD')
    """
    return to_decimal(text), to_currency(text)


# ------------------------------------------------- extraction -> Invoice
def _retype(field, parse):
    """Re-read a Field[str] as a typed Field, keeping its provenance.

    A value that will not parse comes back as None - the field is missing
    rather than wrong, which rules.py reports instead of quietly trusting.
    """
    from arev_ap.models import Field  # local import: models must not import this

    if field is None:
        return None
    parsed = parse(field.value)
    if parsed is None:
        return None
    return Field[type(parsed)](value=parsed, raw_text=field.raw_text, page=field.page,
                               line=field.line, confidence=field.confidence)


def to_invoice(extraction) -> "object":
    """Turn an extract.Extraction (all strings, as printed) into a typed Invoice."""
    from arev_ap.models import Invoice, Line

    get = extraction.fields.get
    currency = get("currency")
    # A currency is often only written next to the total, e.g. "98,400 AMD".
    if currency is None:
        for key in ("total_amount", "net_amount"):
            amount = get(key)
            if amount is not None and to_currency(amount.value):
                from arev_ap.models import Field
                currency = Field[str](value=to_currency(amount.value) or "",
                                      raw_text=amount.raw_text, page=amount.page,
                                      line=amount.line, confidence=amount.confidence)
                break
    else:
        currency = _retype(currency, lambda v: to_currency(v) or None)

    return Invoice(
        source_file=extraction.source_file,
        sha256=extraction.sha256,
        supplier_name=get("supplier_name"),
        supplier_tin=get("supplier_tin"),
        invoice_number=get("invoice_number"),
        invoice_date=_retype(get("invoice_date"), to_date),
        branch=get("branch"),
        service_period_start=_retype(get("service_period_start"), to_date),
        service_period_end=_retype(get("service_period_end"), to_date),
        po_or_contract=get("po_or_contract"),
        lines=[
            Line(description=line.description,
                 item_code=line.item_code,
                 unit=line.unit,
                 quantity=_retype(line.quantity, to_decimal),
                 unit_price=_retype(line.unit_price, to_decimal),
                 line_total=_retype(line.line_total, to_decimal))
            for line in extraction.lines
        ],
        net_amount=_retype(get("net_amount"), to_decimal),
        vat_amount=_retype(get("vat_amount"), to_decimal),
        total_amount=_retype(get("total_amount"), to_decimal),
        currency=currency,
        bank_account=get("bank_account"),
        language=extraction.language,
    )
