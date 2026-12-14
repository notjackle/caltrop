"""Customer records and credit checks."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from __PKG__.money import ZERO, to_money

_ID = re.compile(r"^C-\d{5}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$", re.I)


class CustomerError(ValueError):
    pass


@dataclass(frozen=True)
class Customer:
    id: str
    name: str
    billing_email: str
    state: str
    terms: str = "NET30"
    credit_limit: Decimal = Decimal("25000")
    tax_exempt: bool = False

    @classmethod
    def from_row(cls, row: dict) -> Customer:
        cid = row.get("id", "").strip()
        if not _ID.match(cid):
            raise CustomerError(f"bad customer id {cid!r}")
        email = row.get("billing_email", "").strip()
        if not _EMAIL.match(email):
            raise CustomerError(f"{cid}: bad billing email {email!r}")
        return cls(
            id=cid,
            name=row.get("name", "").strip(),
            billing_email=email.lower(),
            state=row.get("state", "").strip().upper(),
            terms=(row.get("terms") or "NET30").strip().upper(),
            credit_limit=to_money(row.get("credit_limit") or "25000"),
            tax_exempt=str(row.get("tax_exempt", "")).strip().lower() in {"1", "true", "yes", "y"},
        )


def available_credit(customer: Customer, open_balances: list[Decimal]) -> Decimal:
    used = sum(open_balances, ZERO)
    return max(ZERO, customer.credit_limit - used)


def can_invoice(customer: Customer, open_balances: list[Decimal], amount: Decimal) -> bool:
    """Credit hold rule: a new invoice may not push the customer past their limit."""
    return amount <= available_credit(customer, open_balances)
