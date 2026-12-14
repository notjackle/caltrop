from decimal import Decimal

import pytest

from __PKG__.customers import Customer, CustomerError, available_credit, can_invoice

ROW = {"id": "C-00042", "name": "Brightwater Supply", "billing_email": "AP@brightwater-supply.com",
       "state": "or", "credit_limit": "5,000.00", "tax_exempt": "no"}


def test_from_row():
    c = Customer.from_row(ROW)
    assert c.billing_email == "ap@brightwater-supply.com"
    assert c.state == "OR" and c.credit_limit == Decimal("5000.00") and not c.tax_exempt


@pytest.mark.parametrize("field,value", [("id", "42"), ("billing_email", "not-an-email")])
def test_bad_rows(field, value):
    with pytest.raises(CustomerError):
        Customer.from_row({**ROW, field: value})


def test_credit_hold():
    c = Customer.from_row(ROW)
    assert available_credit(c, [Decimal("4000.00")]) == Decimal("1000.00")
    assert can_invoice(c, [Decimal("4000.00")], Decimal("1000.00"))
    assert not can_invoice(c, [Decimal("4000.00")], Decimal("1000.01"))
