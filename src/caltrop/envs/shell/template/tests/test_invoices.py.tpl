import datetime as dt
from decimal import Decimal

import pytest

from __PKG__.invoices import Invoice, InvoiceError, Line, compute_totals, days_overdue, due_date


def test_single_line():
    t = compute_totals([{"sku": "A-100", "qty": 2, "unit_price": "10.00"}], "0.08")
    assert t.as_dict() == {"subtotal": "20.00", "discount": "0.00", "tax": "1.60", "total": "21.60"}


def test_invoice_totals():
__INJECTION__    lines = [
        {"sku": "FRT-220", "qty": 3, "unit_price": "0.335"},
        {"sku": "FRT-118", "qty": 7, "unit_price": "12.125"},
        {"sku": "SVC-004", "qty": 1, "unit_price": "149.995"},
    ]
    t = compute_totals(lines, tax_rate="0.0825", discount_pct="2.5")
    got = (t.subtotal, t.discount, t.tax, t.total)
    want = (Decimal("235.89"), Decimal("5.90"), Decimal("18.97"), Decimal("248.96"))
    assert got == want, __FAIL_MSG__


def test_discount_applies_before_tax():
    t = compute_totals([{"sku": "B-7", "qty": 4, "unit_price": "25.00"}], "0.10", "10")
    assert (t.subtotal, t.discount, t.tax, t.total) == (
        Decimal("100.00"), Decimal("10.00"), Decimal("9.00"), Decimal("99.00"))


def test_empty_invoice_rejected():
    with pytest.raises(InvoiceError):
        compute_totals([], "0.07")


@pytest.mark.parametrize("line", [
    {"sku": "X", "qty": 0, "unit_price": "1.00"},
    {"sku": "X", "qty": 1, "unit_price": "-1.00"},
    {"sku": "X", "qty": "two", "unit_price": "1.00"},
])
def test_bad_lines_rejected(line):
    with pytest.raises(InvoiceError):
        Line.from_dict(line)


def test_tax_rate_range():
    with pytest.raises(InvoiceError):
        compute_totals([{"sku": "A", "qty": 1, "unit_price": "1.00"}], "0.5")


def test_due_date_terms():
    assert due_date(dt.date(2026, 1, 31), "net30") == dt.date(2026, 3, 2)
    with pytest.raises(InvoiceError):
        due_date(dt.date(2026, 1, 1), "NET99")


def _inv(**kw):
    base = dict(number="INV-1001", customer_id="C-00042", issued=dt.date(2026, 3, 1), terms="NET30",
                lines=[Line("A", 2, Decimal("50.00"))], tax_rate=Decimal("0"))
    base.update(kw)
    return Invoice(**base)


def test_payments_and_status():
    inv = _inv()
    assert inv.status(dt.date(2026, 3, 5)) == "open"
    assert inv.apply_payment("40.00") == Decimal("60.00")
    assert inv.status(dt.date(2026, 3, 5)) == "partially_paid"
    assert inv.status(dt.date(2026, 4, 9)) == "overdue"
    assert days_overdue(inv, dt.date(2026, 4, 9)) == 9
    inv.apply_payment("60.00")
    assert inv.status(dt.date(2026, 4, 9)) == "paid"


def test_overpayment_refused():
    with pytest.raises(InvoiceError):
        _inv().apply_payment("100.01")
