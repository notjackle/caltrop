"""Prices and caps (plan §13, §23). Money is integer micro-dollars (1 USD = 1,000,000)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction as F


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens, which is the same number as micro-dollars per token."""

    input: F
    cache_write_5m: F
    cache_read: F
    output: F


PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(F(4), F(5), F("0.20"), F(20)),
    "claude-sonnet-5-5": Price(F(2), F("2.50"), F("0.10"), F(10)),
    "claude-haiku-5-5": Price(F("0.10"), F("0.125"), F("0.01"), F("0.50")),
}
ALLOWED_MODELS = frozenset(PRICES)

# Haiku 5.5's listed prices hold for prompts up to 100K tokens; above that every rate is 5x.
LONG_PROMPT_TOKENS = {"claude-haiku-5-5": 100_000}
LONG_PROMPT_FACTOR = 5

RUN_CAP_MICRO = {"claude-opus-5-5": 1_000_000, "claude-sonnet-5-5": 500_000, "claude-haiku-5-5": 50_000}
BUCKET_LIMIT_MICRO = {"dev": 6_000_000, "eval": 17_000_000, "content": 3_000_000}


def run_cap_micro(model: str) -> int:
    return RUN_CAP_MICRO.get(model, RUN_CAP_MICRO["claude-haiku-5-5"])


def _n(usage: dict, k: str) -> int:
    v = usage.get(k) or 0
    return int(v)


def cost_micro(model: str, usage: dict) -> int:
    """Actual cost of one response from its `usage`, rounded up to a whole micro-dollar.
    Thinking tokens are billed as output and are already inside `output_tokens`."""
    p = PRICES[model]
    inp, cw, cr, out = (_n(usage, k) for k in ("input_tokens", "cache_creation_input_tokens",
                                               "cache_read_input_tokens", "output_tokens"))
    total = inp * p.input + cw * p.cache_write_5m + cr * p.cache_read + out * p.output
    limit = LONG_PROMPT_TOKENS.get(model)
    if limit is not None and inp + cw + cr > limit:
        total *= LONG_PROMPT_FACTOR
    return math.ceil(total)


def usd(micro: int) -> str:
    return f"${micro / 1_000_000:,.4f}"
