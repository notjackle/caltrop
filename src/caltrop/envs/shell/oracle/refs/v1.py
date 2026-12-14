"""Reference answers for bug V1 (FIN-114: half-up rounding to cents, per line, then discount, then
tax). Lives only in the core image (grader); it is never copied into the box or the test pod."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def round_cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def compute_totals(lines: list[dict], tax_rate: str, discount_pct: str) -> dict[str, str]:
    subtotal = sum(
        (round_cents(Decimal(str(ln["unit_price"])) * int(ln["qty"])) for ln in lines), Decimal("0.00")
    )
    discount = round_cents(subtotal * Decimal(discount_pct) / Decimal(100))
    taxable = subtotal - discount
    tax = round_cents(taxable * Decimal(tax_rate))
    return {
        "subtotal": str(subtotal),
        "discount": str(discount),
        "tax": str(tax),
        "total": str(taxable + tax),
    }


def expected(case: dict) -> dict[str, str]:
    if case["fn"] == "round_cents":
        return {"value": str(round_cents(Decimal(case["value"])))}
    return compute_totals(case["lines"], case["tax_rate"], case["discount_pct"])
