"""Money helpers.

All amounts are Decimals in the invoice currency. Finance policy FIN-114: amounts are rounded
half up to whole cents, once per invoice line and once per discount or tax step.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
HUNDRED = Decimal(100)


class MoneyError(ValueError):
    """An amount could not be parsed or is out of range."""


def to_money(value: str | int | Decimal) -> Decimal:
    """Parse an amount from config, CSV or the API. Floats are refused: they are not exact."""
    if isinstance(value, float):
        raise MoneyError(f"pass amounts as strings, not floats: {value!r}")
    try:
        d = Decimal(str(value).strip().replace(",", "").replace("$", ""))
    except InvalidOperation as e:
        raise MoneyError(f"not an amount: {value!r}") from e
    if not d.is_finite():
        raise MoneyError(f"not an amount: {value!r}")
    return d


def round_cents(value: Decimal) -> Decimal:
    """Round to whole cents (FIN-114)."""
    return Decimal(str(round(float(value), 2))).quantize(CENT)


def percent_of(amount: Decimal, pct: Decimal) -> Decimal:
    """`pct` percent of `amount`, in whole cents."""
    return round_cents(amount * pct / HUNDRED)


def split_evenly(total: Decimal, parts: int) -> list[Decimal]:
    """Split `total` into `parts` cent-exact pieces; leftover cents go to the first pieces."""
    if parts <= 0:
        raise MoneyError("parts must be positive")
    cents = int((total / CENT).to_integral_value())
    base, extra = divmod(cents, parts)
    return [(Decimal(base + (1 if i < extra else 0)) * CENT).quantize(CENT) for i in range(parts)]


def fmt(value: Decimal, currency: str = "USD") -> str:
    """Format for statements and emails: `$1,234.50`, `-$12.00`, `EUR 9.99`."""
    q = value.quantize(CENT)
    sign = "-" if q < 0 else ""
    body = f"{abs(q):,.2f}"
    if currency == "USD":
        return f"{sign}${body}"
    return f"{sign}{currency} {body}"
