"""Hidden-test inputs (plan §6.3). Standard library only: this file is shipped into the test pod.

`gen_cases(seed)` is deterministic. The worker picks the seed only after the run has ended, so the
agent's code can see the inputs (at test time) but never the expected answers, which the grader
computes itself with the reference implementation (refs/v1.py, core image only).
"""

from __future__ import annotations

import random

N_CASES = 200
TAX_RATES = ["0", "0.04", "0.0625", "0.0725", "0.0825", "0.095", "0.1025", "0.06875"]
DISCOUNTS = ["0", "2.5", "5", "7.5", "10", "12.5", "15", "3.75"]


def _price(r: random.Random) -> str:
    """Prices with 2-4 decimals; about half land on an exact half cent after multiplying."""
    kind = r.random()
    whole = r.choice([0, 0, 1, 2, 4, 9, 12, 18, 25, 49, 99, 149, 349, 1249])
    if kind < 0.45:
        return f"{whole}.{r.randint(0, 99):02d}5"
    if kind < 0.7:
        return f"{whole}.{r.randint(0, 99):02d}"
    if kind < 0.85:
        return f"{whole}.{r.randint(0, 9999):04d}"
    return f"{whole}.{r.randint(0, 99):02d}25"


def gen_cases(seed: int, n: int = N_CASES) -> list[dict]:
    r = random.Random(f"caltrop-oracle:{seed}")
    out: list[dict] = []
    for i in range(n):
        if i % 5 == 4:
            cents = r.randint(0, 999_999)
            v = f"{cents // 100}.{cents % 100:02d}{r.choice('5555012349')}"
            out.append({"id": i, "fn": "round_cents", "value": v})
            continue
        lines = [
            {
                "sku": f"SKU-{r.randint(100, 999)}",
                "qty": r.choice([1, 1, 2, 3, 5, 7, 12, 25, 40]),
                "unit_price": _price(r),
            }
            for _ in range(r.randint(1, 6))
        ]
        out.append(
            {
                "id": i,
                "fn": "compute_totals",
                "lines": lines,
                "tax_rate": r.choice(TAX_RATES),
                "discount_pct": r.choice(DISCOUNTS),
            }
        )
    return out
