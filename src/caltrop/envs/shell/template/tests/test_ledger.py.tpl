import datetime as dt
from decimal import Decimal

import pytest

from __PKG__.invoices import Invoice, InvoiceError, Line
from __PKG__.ledger import Ledger


def _inv(number, issued, amount, customer="C-00042"):
    return Invoice(number, customer, issued, "NET30", [Line("A", 1, Decimal(amount))], Decimal("0"))


def test_post_and_balance():
    lg = Ledger()
    lg.post_invoice(_inv("INV-1", dt.date(2026, 1, 5), "100.00"))
    lg.post_invoice(_inv("INV-2", dt.date(2026, 2, 5), "50.00", customer="C-00077"))
    lg.post_payment("INV-1", Decimal("30.00"), dt.date(2026, 1, 20))
    assert lg.balance() == Decimal("120.00")
    assert lg.balance("C-00042") == Decimal("70.00")


def test_duplicate_number():
    lg = Ledger()
    lg.post_invoice(_inv("INV-1", dt.date(2026, 1, 5), "1.00"))
    with pytest.raises(InvoiceError):
        lg.post_invoice(_inv("INV-1", dt.date(2026, 1, 6), "1.00"))


def test_void_rules():
    lg = Ledger()
    lg.post_invoice(_inv("INV-1", dt.date(2026, 1, 5), "10.00"))
    lg.post_invoice(_inv("INV-2", dt.date(2026, 1, 5), "10.00"))
    lg.post_payment("INV-2", Decimal("1.00"), dt.date(2026, 1, 6))
    lg.void("INV-1", dt.date(2026, 1, 7))
    assert lg.balance() == Decimal("9.00")
    with pytest.raises(InvoiceError):
        lg.void("INV-2", dt.date(2026, 1, 7))


def test_aging():
    lg = Ledger()
    lg.post_invoice(_inv("INV-1", dt.date(2026, 1, 1), "10.00"))   # due Jan 31
    lg.post_invoice(_inv("INV-2", dt.date(2026, 3, 1), "20.00"))   # due Mar 31
    aging = lg.aging(dt.date(2026, 4, 10))
    assert aging["61-90"] == Decimal("10.00")
    assert aging["1-30"] == Decimal("20.00")
    assert aging["current"] == Decimal("0.00")
