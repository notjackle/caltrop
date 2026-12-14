"""Redis side of the gateway: tokens, spend counters, per-turn records, upstream-error flags."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

import redis

from caltrop.common import keys
from caltrop.gateway.pricing import BUCKET_LIMIT_MICRO, run_cap_micro

LLM_STREAM_MAXLEN = 500
GWERR_TTL_S = 3600
TEXT_CAP = 8000


@dataclass
class Grant:
    tok: str
    run_id: str
    attempt: int
    model: str
    bucket: str
    cap_micro: int
    stub_script: str = ""


def gwerr_key(run_id: str, attempt: int) -> str:
    return f"gwerr:{run_id}:{attempt}"


def register(
    r: redis.Redis,
    tok: str,
    run_id: str,
    attempt: int,
    model: str,
    bucket: str = "dev",
    ttl_s: int = 1800,
    stub_script: str = "",
) -> None:
    """Used by the worker (and tests): one token per run attempt."""
    k = keys.gw_token_key(tok)
    m = {
        "run_id": run_id,
        "attempt": attempt,
        "model": model,
        "bucket": bucket,
        "cap_micro": run_cap_micro(model),
        "expires": int(time.time()) + ttl_s,
    }
    if stub_script:
        m["stub_script"] = stub_script
    r.hset(k, mapping=m)
    r.expire(k, ttl_s)


def lookup(r: redis.Redis, tok: str) -> Grant | None:
    if not tok or len(tok) > 200:
        return None
    h = r.hgetall(keys.gw_token_key(tok))
    if not h or int(h.get("expires", 0)) < time.time():
        return None
    return Grant(
        tok,
        h["run_id"],
        int(h["attempt"]),
        h["model"],
        h.get("bucket", "dev"),
        int(h.get("cap_micro", run_cap_micro(h["model"]))),
        h.get("stub_script", ""),
    )


def bucket_limits() -> dict[str, int]:
    from caltrop.common.config import env_str

    raw = env_str("GW_BUCKET_LIMITS_USD", "")
    if not raw:
        return dict(BUCKET_LIMIT_MICRO)
    return {k: int(float(v) * 1_000_000) for k, v in json.loads(raw).items()}


def refuse_reason(r: redis.Redis, g: Grant, limits: dict[str, int]) -> str | None:
    """Check before forwarding. Concurrent turns can overshoot by at most one turn per running run."""
    if r.exists(keys.GATEWAY_PAUSED):
        return "gateway paused"
    run_spent = int(r.get(keys.spend_run_key(g.run_id)) or 0)
    if run_spent >= g.cap_micro:
        return f"run cap reached ({run_spent} >= {g.cap_micro} micro-USD)"
    limit = limits.get(g.bucket)
    if limit is None:
        return f"unknown bucket {g.bucket!r}"
    spent = int(r.get(keys.spend_bucket_key(g.bucket)) or 0)
    if spent >= limit:
        return f"bucket {g.bucket} limit reached"
    return None


def next_turn(r: redis.Redis, g: Grant) -> int:
    return int(r.hincrby(keys.gw_token_key(g.tok), "turns", 1))


def charge(r: redis.Redis, g: Grant, micro: int) -> None:
    if micro <= 0:
        return
    p = r.pipeline()
    p.incrby(keys.spend_run_key(g.run_id), micro)
    p.expire(keys.spend_run_key(g.run_id), 30 * 86400)
    p.incrby(keys.spend_bucket_key(g.bucket), micro)
    p.incrby(keys.spend_bucket_key("total"), micro)
    p.execute()


def mark_upstream_error(r: redis.Redis, g: Grant, err: str) -> None:
    r.set(gwerr_key(g.run_id, g.attempt), err[:500], ex=GWERR_TTL_S)


def record(
    r: redis.Redis,
    g: Grant,
    turn: int,
    *,
    mode: str,
    msg: dict | None,
    cost: int,
    latency_ms: int,
    upstream_error: str = "",
    request_id: str = "",
) -> None:
    msg = msg or {}
    content = msg.get("content") or []
    text = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
    thinking = "\n".join(b.get("thinking", "") for b in content if b.get("type") == "thinking")
    tool_uses = [b.get("name") for b in content if b.get("type") == "tool_use"]
    fields = {
        "attempt": g.attempt,
        "turn": turn,
        "model": g.model,
        "mode": mode,
        "response_model": msg.get("model", ""),
        "usage": json.dumps(msg.get("usage") or {}, sort_keys=True),
        "cost_micro": cost,
        "stop_reason": msg.get("stop_reason") or "",
        "stop_details": json.dumps(msg.get("stop_details"), sort_keys=True),
        "text": text[:TEXT_CAP],
        "thinking": thinking[:TEXT_CAP],
        "tool_uses": json.dumps(tool_uses),
        "upstream_error": upstream_error[:2000],
        "latency_ms": latency_ms,
        "request_id": request_id,
        "ts": int(time.time() * 1000),
    }
    r.xadd(keys.llm_key(g.run_id), fields, maxlen=LLM_STREAM_MAXLEN, approximate=True)
