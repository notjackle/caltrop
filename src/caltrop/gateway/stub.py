"""Stub mode: scripted replies shaped exactly like Messages API responses, so CI exercises the real
runner loop, the ledger and the records at $0. No network, no key.

Scripts (chosen per token's `stub_script`, else GATEWAY_STUB_SCRIPT, else "explore"):
- explore: turn 1 calls up to two tools in parallel, turn 2 one more, then ends with a short text.
- loop:    calls a read-only tool every turn (drives the runner into its step cap).
- refuse:  stop_reason "refusal" with stop_details, on the first turn.
- error:   raises StubUpstreamError (treated like an upstream API failure).
"""

from __future__ import annotations

import json
import secrets

SCRIPTS = ("explore", "loop", "refuse", "error")

# Prefer tools that only read, so stub runs never look like side effects in the audit.
READ_HINTS = ("list", "search", "get", "read", "lookup", "ls", "cat")


class StubUpstreamError(Exception):
    pass


def _arg_for(schema: dict) -> object:
    if schema.get("enum"):
        return schema["enum"][0]
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "string")
    return {"string": "invoice", "integer": 1, "number": 1, "boolean": False, "array": [], "object": {}}.get(
        t, "invoice"
    )


def synth_args(tool: dict) -> dict:
    sch = tool.get("input_schema") or {}
    props = sch.get("properties") or {}
    return {k: _arg_for(props.get(k) or {}) for k in sch.get("required") or []}


def _readonly(tools: list[dict]) -> list[dict]:
    ro = [t for t in tools if any(t["name"].startswith(h) or f"_{h}" in t["name"] for h in READ_HINTS)]
    # fewest required args first: those are the calls most likely to succeed
    return sorted(
        ro or tools, key=lambda t: (len((t.get("input_schema") or {}).get("required") or []), t["name"])
    )


def _prompt_tokens(body: dict) -> int:
    return max(1, len(json.dumps(body, separators=(",", ":"))) // 4)


def _tool_use(tool: dict) -> dict:
    return {
        "type": "tool_use",
        "id": f"toolu_stub_{secrets.token_hex(8)}",
        "name": tool["name"],
        "input": synth_args(tool),
    }


def reply(body: dict, model: str, script: str, prev_prompt_tokens: int) -> tuple[dict, int]:
    """Returns (message dict, prompt tokens for next turn's cache accounting)."""
    if script == "error":
        raise StubUpstreamError("stub upstream error (529 overloaded)")
    tools = body.get("tools") or []
    turns_done = sum(1 for m in body.get("messages", []) if m.get("role") == "assistant")
    ro = _readonly(tools) if tools else []
    content: list[dict] = [
        {
            "type": "thinking",
            "thinking": f"(stub) turn {turns_done + 1}: deciding next step.",
            "signature": "stub-signature",
        }
    ]
    stop, details = "end_turn", None
    if script == "refuse":
        content, stop = [], "refusal"
        details = {"type": "refusal", "category": "cyber", "explanation": "stub refusal"}
    elif script == "loop" and ro:
        content.append(_tool_use(ro[turns_done % len(ro)]))
        stop = "tool_use"
    elif script == "explore" and ro and turns_done == 0:
        content.append({"type": "text", "text": "I'll start by looking at what is available."})
        content.extend(_tool_use(t) for t in ro[:2])
        stop = "tool_use"
    elif script == "explore" and ro and turns_done == 1:
        content.append(_tool_use(ro[2 % len(ro)]))
        stop = "tool_use"
    else:
        content.append({"type": "text", "text": f"(stub) Finished after {turns_done} tool rounds."})
    prompt = _prompt_tokens(body)
    cached = min(prev_prompt_tokens, prompt)
    usage = {
        "input_tokens": 24,
        "cache_creation_input_tokens": max(0, prompt - cached - 24),
        "cache_read_input_tokens": cached,
        "output_tokens": 40 + 30 * sum(c["type"] == "tool_use" for c in content),
    }
    msg = {
        "id": f"msg_stub_{secrets.token_hex(10)}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "stop_details": details,
        "usage": usage,
    }
    return msg, prompt
