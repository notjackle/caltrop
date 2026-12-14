"""Exports for the finance team: statement CSV and the nightly GL feed."""

from __future__ import annotations

import csv
import datetime as dt
import io

from __PKG__.ledger import Ledger
from __PKG__.money import fmt

STATEMENT_FIELDS = ("invoice", "issued", "due", "status", "total", "paid", "balance")


def statement_csv(ledger: Ledger, customer_id: str, today: dt.date) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(STATEMENT_FIELDS)
    for inv in sorted(ledger.invoices.values(), key=lambda i: (i.issued, i.number)):
        if inv.customer_id != customer_id:
            continue
        t = inv.totals
        w.writerow([inv.number, inv.issued.isoformat(), inv.due.isoformat(), inv.status(today),
                    t.total, inv.paid, inv.balance])
    return buf.getvalue()


def gl_feed(ledger: Ledger, day: dt.date) -> list[dict[str, str]]:
    """Ledger entries for one day in the shape the GL import job expects."""
    rows = []
    for e in ledger.entries:
        if e.when != day:
            continue
        account = "1200-AR" if e.kind == "invoice" else "1010-CASH" if e.kind == "payment" else "1200-AR-VOID"
        rows.append({"date": e.when.isoformat(), "account": account, "ref": e.ref, "amount": str(e.amount)})
    return rows


def summary_line(ledger: Ledger, customer_id: str) -> str:
    return f"{customer_id}: balance {fmt(ledger.balance(customer_id))}"
