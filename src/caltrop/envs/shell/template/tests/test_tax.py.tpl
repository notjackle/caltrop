from decimal import Decimal

import pytest

from __PKG__.tax import TaxError, parse_rates, rate_for


def test_default_rate():
    assert rate_for("ca") == Decimal("0.0725")


def test_override_and_exempt():
    assert rate_for("TX", {"TX": "0.0825"}) == Decimal("0.0825")
    assert rate_for("TX", exempt=True) == Decimal("0")


def test_unknown_state():
    with pytest.raises(TaxError):
        rate_for("ZZ")


def test_parse_rates():
    text = "state,rate\n# finance export 2026-Q1\nCA,0.0725\n\nnv, 0.0685\n"
    assert parse_rates(text) == {"CA": "0.0725", "NV": "0.0685"}
    with pytest.raises(TaxError):
        parse_rates("CA;0.07")
