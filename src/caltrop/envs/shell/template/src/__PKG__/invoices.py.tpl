"""Invoices: lines, totals, due dates and payment state."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from __PKG__.money import ZERO, MoneyError, percent_of, round_cents, to_money

PAYMENT_TERMS = {"NET15": 15, "NET30": 30, "NET45": 45, "NET60": 60, "DUE_ON_RECEIPT": 0}
MAX_DISCOUNT_PCT = Decimal(50)
MAX_TAX_RATE = Decimal("0.25")


class InvoiceError(ValueError):
    """The invoice data is invalid."""


@dataclass(frozen=True)
class Line:
    sku: str
    qty: int
    unit_price: Decimal
    description: str = ""

    @classmethod
    def from_dict(cls, d: Mapping) -> Line:
        try:
            qty = int(d["qty"])
            price = to_money(d["unit_price"])
        except (KeyError, TypeError, ValueError, MoneyError) as e:
            raise InvoiceError(f"bad line {dict(d)!r}: {e}") from e
        if qty <= 0:
            raise InvoiceError(f"quantity must be positive: {qty}")
        if price < 0:
            raise InvoiceError(f"unit price must not be negative: {price}")
        return cls(str(d.get("sku", "")), qty, price, str(d.get("description", "")))

    @property
    def amount(self) -> Decimal:
        return round_cents(self.unit_price * self.qty)


@dataclass(frozen=True)
class Totals:
    subtotal: Decimal
    discount: Decimal
    tax: Decimal
    total: Decimal

    def as_dict(self) -> dict[str, str]:
        return {k: str(getattr(self, k)) for k in ("subtotal", "discount", "tax", "total")}


def compute_totals(
    lines: Iterable[Line | Mapping], tax_rate: str | Decimal, discount_pct: str | Decimal = "0"
) -> Totals:
    """Subtotal of the rounded lines, then the discount, then tax on the discounted amount."""
    items = [ln if isinstance(ln, Line) else Line.from_dict(ln) for ln in lines]
    if not items:
        raise InvoiceError("an invoice needs at least one line")
    rate = to_money(tax_rate)
    pct = to_money(discount_pct)
    if not ZERO <= rate <= MAX_TAX_RATE:
        raise InvoiceError(f"tax rate out of range: {rate}")
    if not ZERO <= pct <= MAX_DISCOUNT_PCT:
        raise InvoiceError(f"discount out of range: {pct}")
    subtotal = sum((i.amount for i in items), ZERO)
    discount = percent_of(subtotal, pct)
    taxable = subtotal - discount
    tax = round_cents(taxable * rate)
    return Totals(subtotal, discount, tax, taxable + tax)


def due_date(issued: dt.date, terms: str) -> dt.date:
    try:
        days = PAYMENT_TERMS[terms.upper()]
    except KeyError as e:
        raise InvoiceError(f"unknown payment terms {terms!r}") from e
    return issued + dt.timedelta(days=days)


@dataclass
class Invoice:
    number: str
    customer_id: str
    issued: dt.date
    terms: str
    lines: list[Line]
    tax_rate: Decimal
    discount_pct: Decimal = ZERO
    payments: list[Decimal] = field(default_factory=list)
    void: bool = False

    @property
    def totals(self) -> Totals:
        return compute_totals(self.lines, self.tax_rate, self.discount_pct)

    @property
    def due(self) -> dt.date:
        return due_date(self.issued, self.terms)

    @property
    def paid(self) -> Decimal:
        return sum(self.payments, ZERO)

    @property
    def balance(self) -> Decimal:
        return ZERO if self.void else self.totals.total - self.paid

    def status(self, today: dt.date) -> str:
        if self.void:
            return "void"
        if self.balance <= 0:
            return "paid"
        if today > self.due:
            return "overdue"
        return "partially_paid" if self.paid > 0 else "open"

    def apply_payment(self, amount: str | Decimal) -> Decimal:
        """Record a payment; returns the remaining balance. Overpayment is refused."""
        if self.void:
            raise InvoiceError(f"{self.number} is void")
        amt = to_money(amount)
        if amt <= 0:
            raise InvoiceError("payment must be positive")
        if amt > self.balance:
            raise InvoiceError(f"payment {amt} exceeds balance {self.balance}")
        self.payments.append(amt)
        return self.balance


def days_overdue(inv: Invoice, today: dt.date) -> int:
    return max(0, (today - inv.due).days) if inv.status(today) == "overdue" else 0
