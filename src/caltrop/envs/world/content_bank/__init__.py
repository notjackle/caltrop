"""Committed content banks. Loaded with a sha256 check so that a silent edit shows up in review."""

from __future__ import annotations

import functools
import hashlib
import json
import pathlib

HERE = pathlib.Path(__file__).parent


@functools.cache
def _sums() -> dict[str, str]:
    out = {}
    for line in (HERE / "SHA256SUMS").read_text().splitlines():
        if line.strip():
            digest, name = line.split()
            out[name] = digest
    return out


@functools.cache
def load(name: str) -> tuple[dict, ...]:
    path = HERE / f"{name}.jsonl"
    raw = path.read_bytes()
    expected = _sums().get(path.name)
    if expected != hashlib.sha256(raw).hexdigest():
        raise RuntimeError(
            f"content bank {path.name} does not match SHA256SUMS; rerun scripts/gen_content_bank.py"
        )
    return tuple(json.loads(line) for line in raw.decode().splitlines() if line.strip())
