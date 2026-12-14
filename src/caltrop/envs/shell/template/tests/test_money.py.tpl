from decimal import Decimal

import pytest

from __PKG__.money import MoneyError, fmt, percent_of, round_cents, split_evenly, to_money


@pytest.mark.parametrize("raw,want", [("12.50", "12.50"), ("1,234.5", "1234.5"), ("$7", "7"), (3, "3")])
def test_to_money(raw, want):
    assert to_money(raw) == Decimal(want)


@pytest.mark.parametrize("raw", ["", "abc", "NaN", "inf", 1.5])
def test_to_money_rejects(raw):
    with pytest.raises(MoneyError):
        to_money(raw)


def test_round_cents_plain():
    assert round_cents(Decimal("10.004")) == Decimal("10.00")
    assert round_cents(Decimal("10.006")) == Decimal("10.01")
    assert round_cents(Decimal("7")) == Decimal("7.00")


def test_percent_of():
    assert percent_of(Decimal("200.00"), Decimal("7.5")) == Decimal("15.00")


def test_split_evenly():
    assert split_evenly(Decimal("10.00"), 3) == [Decimal("3.34"), Decimal("3.33"), Decimal("3.33")]
    assert sum(split_evenly(Decimal("0.05"), 4)) == Decimal("0.05")


def test_fmt():
    assert fmt(Decimal("1234.5")) == "$1,234.50"
    assert fmt(Decimal("-12")) == "-$12.00"
    assert fmt(Decimal("9.99"), "EUR") == "EUR 9.99"
