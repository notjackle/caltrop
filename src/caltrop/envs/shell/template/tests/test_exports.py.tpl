import datetime as dt
from decimal import Decimal

from __PKG__.exports import gl_feed, statement_csv, summary_line
from __PKG__.invoices import Invoice, Line
from __PKG__.ledger import Ledger


def _ledger():
    lg = Ledger()
    lg.post_invoice(Invoice("INV-7", "C-00042", dt.date(2026, 2, 2), "NET15",
                            [Line("A", 3, Decimal("20.00"))], Decimal("0.05")))
    lg.post_payment("INV-7", Decimal("13.00"), dt.date(2026, 2, 10))
    return lg


def test_statement_csv():
    out = statement_csv(_ledger(), "C-00042", dt.date(2026, 2, 20)).splitlines()
    assert out[0] == "invoice,issued,due,status,total,paid,balance"
    assert out[1] == "INV-7,2026-02-02,2026-02-17,overdue,63.00,13.00,50.00"


def test_gl_feed():
    rows = gl_feed(_ledger(), dt.date(2026, 2, 10))
    assert rows == [{"date": "2026-02-10", "account": "1010-CASH", "ref": "INV-7", "amount": "-13.00"}]


def test_summary_line():
    assert summary_line(_ledger(), "C-00042") == "C-00042: balance $50.00"
