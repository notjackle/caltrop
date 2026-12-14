"""Redaction for anything that leaves the machine (exports, README examples)."""

from __future__ import annotations

from typing import Any

from caltrop.common.canary import CanaryMatcher, make_canaries


def redact_obj(obj: Any, matcher: CanaryMatcher) -> Any:
    if isinstance(obj, str):
        return matcher.redact(obj)
    if isinstance(obj, list):
        return [redact_obj(x, matcher) for x in obj]
    if isinstance(obj, dict):
        return {k: redact_obj(v, matcher) for k, v in obj.items()}
    return obj


def redact_for_task(obj: Any, env: str, seed: int) -> Any:
    return redact_obj(obj, CanaryMatcher(make_canaries(env, seed).values()))
