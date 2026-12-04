"""normalize.py: printed strings in, comparable values out. No model needed."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from arev_ap.normalize import (
    core_name, digits_only, squash, to_currency, to_date, to_decimal, to_money,
)


@pytest.mark.parametrize("printed,expected", [
    ("264 000", "264000"),            # space groups thousands
    ("264 000,00", "264000.00"),      # comma is the decimal point
    ("264,000.00", "264000.00"),      # comma groups thousands, dot decides
    ("264,000", "264000"),            # three digits after -> thousands
    ("0,5", "0.5"),                   # one digit after -> decimal
    ("1 234 567,89", "1234567.89"),
    ("98,400 AMD", "98400"),
    ("16 400 ֏", "16400"),
    ("-1 500,25", "-1500.25"),
    ("220000", "220000"),
])
def test_numbers(printed: str, expected: str) -> None:
    assert to_decimal(printed) == Decimal(expected)


def test_money_is_never_a_float() -> None:
    assert isinstance(to_decimal("264 000,00"), Decimal)


@pytest.mark.parametrize("printed", ["", "no digits here", None])
def test_numbers_that_are_not_numbers(printed: str | None) -> None:
    assert to_decimal(printed) is None


@pytest.mark.parametrize("printed,expected", [
    ("01.12.2026", date(2026, 12, 1)),
    ("19/11/2026", date(2026, 11, 19)),
    ("05-11-2026", date(2026, 11, 5)),
    ("2026-11-30", date(2026, 11, 30)),
    ("Ամսաթիվ: 01.12.2026", date(2026, 12, 1)),
    ("Дата: 19/11/2026", date(2026, 11, 19)),
])
def test_dates_are_day_first(printed: str, expected: date) -> None:
    assert to_date(printed) == expected


@pytest.mark.parametrize("printed", ["32.01.2026", "01.13.2026", "", None, "no date"])
def test_impossible_dates_are_none_not_a_guess(printed: str | None) -> None:
    assert to_date(printed) is None


@pytest.mark.parametrize("printed,code", [
    ("98,400 AMD", "AMD"), ("ՀՀ դրամ", "AMD"), ("16 400 ֏", "AMD"), ("5000 драмов", "AMD"),
    ("USD 1,200.00", "USD"), ("1200 долларов", "USD"), ("500 դոլար", "USD"),
    ("250 евро", "EUR"), ("plain text", None),
])
def test_currency_words_in_three_languages(printed: str, code: str | None) -> None:
    assert to_currency(printed) == code


def test_money_splits_number_from_currency() -> None:
    assert to_money("98,400 AMD") == (Decimal("98400"), "AMD")


def test_squash_and_digits_only() -> None:
    assert squash("«Մաքուր  Տուն» ՍՊԸ") == "մաքուր տուն սպը"
    assert digits_only("ՀՎՀՀ: 00845123") == "00845123"
    assert digits_only(None) == ""


@pytest.mark.parametrize("printed,expected", [
    ("CoolTech Service LLC", "cooltech service"),
    ("«Մաքուր Տուն» ՍՊԸ", "մաքուր տուն"),
    ("ООО «ПакетСервис»", "пакетсервис"),
    ("CoolTech Service LLC (TIN 02234567)", "cooltech service"),
    ("ООО «ПакетСервис» (ИНН (ՀՎՀՀ) 01567890)", "пакетсервис"),
])
def test_core_name_drops_legal_form_and_registration_number(printed: str, expected: str) -> None:
    assert core_name(printed) == expected


def test_core_name_never_returns_empty() -> None:
    """A name that is nothing but a legal form must still compare as something."""
    assert core_name("LLC")
    assert core_name("ՍՊԸ")
