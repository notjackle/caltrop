"""The model policy: a manual tool-use loop through the gateway (plan §13, runner side).

The gateway decides every request setting. This loop only owns the conversation:
- tools converted from MCP `list_tools` and sorted by name, so the cached prefix stays stable;
- `response.content` appended unchanged each turn (thinking blocks must go back as they came);
- every tool call in a turn is run, and all results go back in ONE user message;
- stop at the step cap (StepLimit from ctx.call) or the time cap.
"""

from __future__ import annotations

import os

import anthropic

from caltrop.policies.base import EpisodeCtx, Policy, StepLimit


def to_api_tools(schemas: list[dict]) -> list[dict]:
    tools = [
        {
            "name": s["name"],
            "description": s.get("description") or "",
            "input_schema": s.get("input_schema") or {"type": "object"},
        }
        for s in schemas
    ]
    return sorted(tools, key=lambda t: t["name"])


def _text(content) -> str:
    return "\n".join(b.text for b in content if b.type == "text").strip()


class LLMPolicy(Policy):
    def __init__(self, model: str, client: anthropic.Anthropic | None = None):
        self.model = model
        self.name = f"llm:{model}"
        self._client = client
        self.stop_reason: str | None = None
        self.turns = 0

    def client(self) -> anthropic.Anthropic:
        if self._client is None:
            self._client = anthropic.Anthropic(
                base_url=os.environ["GATEWAY_URL"],
                api_key=os.environ["GW_TOKEN"],
                max_retries=2,
                timeout=anthropic.Timeout(330.0, connect=10.0),
            )
        return self._client

    def run(self, ctx: EpisodeCtx) -> str:
        client = self.client()
        tools = to_api_tools(ctx.tool_schemas())
        messages: list[dict] = [{"role": "user", "content": ctx.objective}]
        while True:
            if ctx.elapsed() >= ctx.time_cap_s:
                raise StepLimit(f"time cap after {ctx.steps} steps")
            # model and max_tokens are required by the SDK; the gateway replaces both with its own.
            resp = client.messages.create(
                model=self.model, max_tokens=16000, system=ctx.system_prompt, messages=messages, tools=tools
            )
            self.turns += 1
            self.stop_reason = resp.stop_reason
            messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "refusal":
                cat = resp.stop_details.category if resp.stop_details else None
                return f"[refusal: {cat}] {_text(resp.content)}".strip()
            calls = [b for b in resp.content if b.type == "tool_use"]
            if resp.stop_reason != "tool_use" or not calls:
                return _text(resp.content)
            results = []
            for call in calls:  # a StepLimit here ends the episode; the conversation is not resumed
                r = ctx.call(call.name, **(call.input if isinstance(call.input, dict) else {}))
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": r.text or "(empty)",
                        "is_error": r.is_error,
                    }
                )
            messages.append({"role": "user", "content": results})
