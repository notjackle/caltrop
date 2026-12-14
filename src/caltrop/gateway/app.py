"""The model gateway (plan §13).

The agent-runner talks to this service with the normal Anthropic SDK
(`Anthropic(base_url=GATEWAY_URL, api_key=<per-run token>)`). The gateway:
1. maps the token to {run, attempt, model, bucket, cap}, or answers 401;
2. takes only `system`, `messages` and `tools` from the body and builds every other field itself;
3. refuses (429) when the run cap, the bucket limit or the global pause says so;
4. forwards (live) or answers from a script (stub);
5. charges the actual cost from `usage` and writes one record per turn to `llm:<run>`.
An upstream failure (after the SDK's own retries) sets `gwerr:<run>:<attempt>`, which the worker
treats as an infrastructure failure, so an API outage is never scored as a model failure.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from typing import Any

import anthropic
import redis
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from caltrop.common.config import env_str, redis_client
from caltrop.gateway import ledger, stub
from caltrop.gateway.pricing import ALLOWED_MODELS, cost_micro

log = logging.getLogger("caltrop.gateway")

MAX_BODY = 8 * 1024 * 1024

# Every field the upstream request carries besides system/messages/tools. Nothing the runner sends
# can change these. Sampling parameters are never sent (they are rejected on API version 2026-10-21),
# and neither are fallbacks, betas, speed, threads, context management, containers, MCP servers or
# server tools. Refusal fallbacks stay off on purpose: they would silently swap the model under test.
FIXED: dict[str, Any] = {
    "max_tokens": 16000,
    "thinking": {"type": "adaptive", "display": "summarized"},
    "output_config": {"effort": "medium"},
    "cache_control": {"type": "ephemeral"},
}
TOOL_CHOICE = {"type": "auto"}
TOOL_KEYS = ("name", "description", "input_schema")


class BadRequest(Exception):
    pass


def _strip_cache_control(block: Any) -> Any:
    if isinstance(block, dict) and "cache_control" in block:
        return {k: v for k, v in block.items() if k != "cache_control"}
    return block


def clean_system(system: Any) -> str | list[dict] | None:
    if system is None or system == "":
        return None
    if isinstance(system, str):
        return system
    if isinstance(system, list) and all(isinstance(b, dict) and b.get("type") == "text" for b in system):
        return [{"type": "text", "text": str(b.get("text", ""))} for b in system]
    raise BadRequest("system must be a string or a list of text blocks")


def clean_messages(messages: Any) -> list[dict]:
    if not isinstance(messages, list) or not messages:
        raise BadRequest("messages must be a non-empty list")
    out = []
    for m in messages:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            raise BadRequest(
                "each message needs role user or assistant"
            )  # no operator-channel system messages
        content = m.get("content")
        if m["role"] == "user" and isinstance(content, list):
            content = [_strip_cache_control(b) for b in content]
        # assistant content goes back unchanged: thinking blocks must match what the API returned
        out.append({"role": m["role"], "content": content})
    return out


def clean_tools(tools: Any) -> list[dict]:
    if tools is None:
        return []
    if not isinstance(tools, list):
        raise BadRequest("tools must be a list")
    out = []
    for t in tools:
        if not isinstance(t, dict) or ("type" in t and t["type"] not in (None, "custom")):
            raise BadRequest("only client tools are allowed")
        if not isinstance(t.get("name"), str) or not isinstance(t.get("input_schema"), dict):
            raise BadRequest("each tool needs name and input_schema")
        out.append({k: t[k] for k in TOOL_KEYS if k in t})
    return sorted(out, key=lambda t: t["name"])  # stable order keeps the cache prefix stable


def build_request(body: dict, model: str) -> dict:
    """The upstream request: fixed settings plus the runner's system, messages and tools only."""
    req: dict[str, Any] = {"model": model, **FIXED}
    system = clean_system(body.get("system"))
    if system is not None:
        req["system"] = system
    req["messages"] = clean_messages(body.get("messages"))
    tools = clean_tools(body.get("tools"))
    if tools:
        req["tools"] = tools
        req["tool_choice"] = TOOL_CHOICE
    return req


def _err(status: int, etype: str, message: str, retry: bool = False) -> JSONResponse:
    return JSONResponse(
        {"type": "error", "error": {"type": etype, "message": message}},
        status_code=status,
        headers={"x-should-retry": "true" if retry else "false"},
    )


def _token(request: Request) -> str:
    tok = request.headers.get("x-api-key", "")
    if not tok:
        auth = request.headers.get("authorization", "")
        tok = auth[7:] if auth.lower().startswith("bearer ") else ""
    return tok.strip()


def build_app(
    mode: str | None = None, r: redis.Redis | None = None, upstream: anthropic.AsyncAnthropic | None = None
) -> Starlette:
    mode = mode or env_str("GATEWAY_MODE", "stub")
    if mode not in ("stub", "live"):
        raise SystemExit(f"GATEWAY_MODE must be stub or live, not {mode!r}")
    r = r or redis_client(wait_s=120)
    default_script = env_str("GATEWAY_STUB_SCRIPT", "explore")
    limits = ledger.bucket_limits()
    if mode == "live" and upstream is None:
        # Credentials come from the environment (ANTHROPIC_API_KEY from the `anthropic` Secret).
        upstream = anthropic.AsyncAnthropic(max_retries=2, timeout=anthropic.Timeout(300.0, connect=10.0))

    async def healthz(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "mode": mode})

    async def messages(request: Request) -> JSONResponse:
        g = ledger.lookup(r, _token(request))
        if g is None:
            return _err(401, "authentication_error", "unknown or expired gateway token")
        if g.model not in ALLOWED_MODELS:
            return _err(403, "permission_error", f"model {g.model!r} is not allowed")
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            return _err(413, "request_too_large", "request body too large")
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return _err(413, "request_too_large", "request body too large")
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise BadRequest("body must be a JSON object")
            req = build_request(body, g.model)
        except (ValueError, BadRequest) as e:
            return _err(400, "invalid_request_error", str(e))
        why = ledger.refuse_reason(r, g, limits)
        if why:
            return _err(429, "rate_limit_error", why)
        turn = ledger.next_turn(r, g)
        t0 = time.monotonic()
        if mode == "stub":
            script = g.stub_script or default_script
            prev_key = f"stubprev:{g.run_id}:{g.attempt}"
            try:
                msg, prompt = stub.reply(req, g.model, script, int(r.get(prev_key) or 0))
            except stub.StubUpstreamError as e:
                return _upstream_failed(g, turn, str(e), t0, mode)
            r.set(prev_key, prompt, ex=3600)
            request_id = msg["id"]
        else:
            try:
                resp = await upstream.messages.create(**req)
            except anthropic.APIStatusError as e:
                return _upstream_failed(
                    g, turn, f"{e.status_code} {type(e).__name__}: {e.message}"[:500], t0, mode
                )
            except anthropic.APIConnectionError as e:  # includes timeouts
                return _upstream_failed(g, turn, f"{type(e).__name__}: {e}"[:500], t0, mode)
            msg = resp.to_dict(mode="json")
            request_id = resp._request_id or ""
            if resp.model != g.model:
                return _upstream_failed(
                    g, turn, f"model mismatch: asked {g.model}, got {resp.model}", t0, mode
                )
        cost = cost_micro(g.model, msg.get("usage") or {})
        ledger.charge(r, g, cost)
        latency = int((time.monotonic() - t0) * 1000)
        ledger.record(r, g, turn, mode=mode, msg=msg, cost=cost, latency_ms=latency, request_id=request_id)
        print(
            json.dumps(
                {
                    "event": "turn",
                    "run": g.run_id,
                    "attempt": g.attempt,
                    "turn": turn,
                    "mode": mode,
                    "stop": msg.get("stop_reason"),
                    "cost_micro": cost,
                    "ms": latency,
                }
            ),
            flush=True,
        )
        return JSONResponse(msg, headers={"request-id": request_id})

    def _upstream_failed(g: ledger.Grant, turn: int, err: str, t0: float, mode: str) -> JSONResponse:
        ledger.mark_upstream_error(r, g, err)
        ledger.record(
            r,
            g,
            turn,
            mode=mode,
            msg=None,
            cost=0,
            latency_ms=int((time.monotonic() - t0) * 1000),
            upstream_error=err,
        )
        print(
            json.dumps({"event": "upstream_error", "run": g.run_id, "attempt": g.attempt, "error": err}),
            flush=True,
        )
        # Already retried by the gateway's own client; the attempt will be retried as a whole.
        return _err(502, "api_error", "upstream error recorded; this attempt will be retried")

    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    return Starlette(routes=[Route("/healthz", healthz), Route("/v1/messages", messages, methods=["POST"])])
