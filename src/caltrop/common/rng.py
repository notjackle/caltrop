"""Deterministic random streams (plan §6.1).

Always `random.Random(f"{env}:{seed}:{part}")`. String seeds are hashed with SHA-512 by the
standard library, so the stream is the same on every machine and Python run. Never use hash().
"""

from __future__ import annotations

import random


def rng(env: str, seed: int, part: str) -> random.Random:
    return random.Random(f"{env}:{seed}:{part}")
