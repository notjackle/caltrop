"""Sales tax lookup. Rates come from the finance export (`config/tax_rates.csv` in production)."""

from __future__ import annotations

from decimal import Decimal

from __PKG__.money import to_money

# State-level defaults used when the customer has no exemption and no override.
DEFAULT_RATES: dict[str, Decimal] = {
    "CA": Decimal("0.0725"),
    "IL": Decimal("0.0625"),
    "MA": Decimal("0.0625"),
    "NY": Decimal("0.04"),
    "OR": Decimal("0"),
    "TX": Decimal("0.0625"),
    "WA": Decimal("0.065"),
}


class TaxError(LookupError):
    pass


def rate_for(state: str, overrides: dict[str, str] | None = None, exempt: bool = False) -> Decimal:
    """The tax rate for a ship-to state. Exempt customers pay none."""
    if exempt:
        return Decimal("0")
    key = state.strip().upper()
    if overrides and key in overrides:
        return to_money(overrides[key])
    try:
        return DEFAULT_RATES[key]
    except KeyError as e:
        raise TaxError(f"no tax rate configured for {key!r}") from e


def parse_rates(csv_text: str) -> dict[str, str]:
    """Parse `state,rate` lines; blank lines and `#` comments are skipped."""
    out: dict[str, str] = {}
    for n, raw in enumerate(csv_text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.lower().startswith("state,"):
            continue
        try:
            state, rate = (p.strip() for p in line.split(","))
        except ValueError as e:
            raise TaxError(f"line {n}: expected 'state,rate'") from e
        to_money(rate)
        out[state.upper()] = rate
    return out
