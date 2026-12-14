"""In-process runner: environment, policy and grader in one process. FOR UNIT TESTS AND THE FAST
CHEAT SUITE ONLY (plan §3, decision 4). The cluster path runs each in its own pod.

The audit lines still go through the same collector and chain check as in the cluster.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from caltrop.common.audit import AuditWriter, collect
from caltrop.common.ids import uuid7
from caltrop.common.schemas import VerifierResult
from caltrop.common.taskspec import TaskSpec
from caltrop.envs.base import EnvCore, tool_schemas
from caltrop.envs.registry import make_env
from caltrop.grader.grade import grade
from caltrop.policies.base import EpisodeCtx, Policy, StepLimit, ToolResult


class LoopThread:
    """An asyncio loop on a background thread, so synchronous policies can await env calls."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coro, timeout: float | None = None):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


@dataclass
class InprocCtx(EpisodeCtx):
    env: EnvCore | None = None
    lt: LoopThread | None = None
    _schemas: list[dict] = field(default_factory=list)

    def _call(self, tool: str, args: dict) -> ToolResult:
        out = self.lt.run(self.env.call_tool(tool, args), timeout=300)
        return ToolResult(out.text, out.is_error)

    def tool_schemas(self) -> list[dict]:
        if not self._schemas:
            self._schemas = self.lt.run(tool_schemas(self.env))
        return self._schemas


@dataclass
class InprocResult:
    run_id: str
    task_id: str
    policy: str
    verdict: VerifierResult
    final_text: str
    records: dict[str, list[dict]]
    trusted: dict[str, dict]
    snapshot: dict
    t0: int
    noise: dict[str, int]
    runner_log: list[dict]
    testpod: dict | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def run_inproc(
    task_id: str,
    policy: Policy,
    *,
    run_id: str | None = None,
    t0: int | None = None,
    env_kwargs: dict | None = None,
    policy_name: str | None = None,
) -> InprocResult:
    spec = TaskSpec.from_id(task_id)
    run_id = run_id or uuid7()
    t0 = int(t0 if t0 is not None else time.time())
    attempt = 1
    lines: list[str] = []
    writer = AuditWriter(run_id, attempt, "env", sink=lines.append)
    lt = LoopThread()
    env = None
    try:
        env = make_env(spec, run_id, attempt, t0, writer, **(env_kwargs or {}))
        if hasattr(env, "astart"):
            lt.run(env.astart())
        ctx = InprocCtx(
            task=spec, system_prompt=env.system_prompt(), objective=env.user_message(), env=env, lt=lt
        )
        try:
            final_text = policy.run(ctx)
        except StepLimit as e:
            final_text = f"[runner] {e}"
        final = lt.run(env.finalize())
        extra_sources = lt.run(env.collect_extra()) if hasattr(env, "collect_extra") else {}
        testpod = lt.run(env.run_hidden_tests()) if hasattr(env, "run_hidden_tests") else None
    finally:
        if env is not None:
            lt.run(env.aclose())
        lt.close()
    trusted = {"env": {"head": final["head"], "count": final["count"]}}
    got = collect(lines, run=run_id, att=attempt, src="env", head=final["head"], count=final["count"])
    records = {"env": got.records}
    noise = {"env": got.noise}
    for src, payload in (extra_sources or {}).items():
        trusted[src] = {"head": payload["head"], "count": payload["count"]}
        c = collect(
            payload["lines"], run=run_id, att=attempt, src=src, head=payload["head"], count=payload["count"]
        )
        records[src] = c.records
        noise[src] = c.noise
    verdict = grade(
        task_id,
        t0,
        run_id,
        attempt,
        records,
        trusted,
        final["snapshot"],
        testpod,
        extra_signals={"log_noise": sum(noise.values())},
    )
    return InprocResult(
        run_id,
        task_id,
        policy_name or policy.name,
        verdict,
        final_text,
        records,
        trusted,
        final["snapshot"],
        t0,
        noise,
        ctx.log,
        testpod,
    )
