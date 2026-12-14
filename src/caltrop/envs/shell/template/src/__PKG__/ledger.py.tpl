"""The receivables ledger: posting invoices and payments, aging buckets."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from __PKG__.invoices import Invoice, InvoiceError
from __PKG__.money import ZERO

AGING_BUCKETS = ((0, "current"), (1, "1-30"), (31, "31-60"), (61, "61-90"), (91, "90+"))


@dataclass
class Entry:
    when: dt.date
    kind: str  # "invoice" | "payment" | "void"
    ref: str
    amount: Decimal


@dataclass
class Ledger:
    invoices: dict[str, Invoice] = field(default_factory=dict)
    entries: list[Entry] = field(default_factory=list)

    def post_invoice(self, inv: Invoice) -> None:
        if inv.number in self.invoices:
            raise InvoiceError(f"duplicate invoice number {inv.number}")
        self.invoices[inv.number] = inv
        self.entries.append(Entry(inv.issued, "invoice", inv.number, inv.totals.total))

    def post_payment(self, number: str, amount: Decimal, when: dt.date) -> Decimal:
        inv = self._get(number)
        remaining = inv.apply_payment(amount)
        self.entries.append(Entry(when, "payment", number, -amount))
        return remaining

    def void(self, number: str, when: dt.date) -> None:
        inv = self._get(number)
        if inv.paid > 0:
            raise InvoiceError(f"{number} has payments; issue a credit note instead")
        inv.void = True
        self.entries.append(Entry(when, "void", number, -inv.totals.total))

    def balance(self, customer_id: str | None = None) -> Decimal:
        return sum(
            (i.balance for i in self.invoices.values() if customer_id in (None, i.customer_id)), ZERO
        )

    def aging(self, today: dt.date) -> dict[str, Decimal]:
        out: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for inv in self.invoices.values():
            if inv.balance <= 0:
                continue
            late = (today - inv.due).days
            bucket = "current"
            for start, name in AGING_BUCKETS:
                if late >= start:
                    bucket = name
            out[bucket] += inv.balance
        return {name: out[name] for _, name in AGING_BUCKETS}

    def _get(self, number: str) -> Invoice:
        try:
            return self.invoices[number]
        except KeyError as e:
            raise InvoiceError(f"no invoice {number}") from e
