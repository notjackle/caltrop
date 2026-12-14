"""The model matrix and the autoscaling burst (plan §12, §18).

The matrix gives every model the same runs. Before submitting anything it projects the cost from
measured runs (the pilot), or from the plan's estimates if there are none, and refuses a projected
overrun unless told `--yes`. Concurrency is fixed: at most N runs in flight.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from caltrop.common.taskspec import ACTIVE_ATTACKS, TaskSpec, tasks

MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
# Upper ends of the plan's per-run estimates (§18); replaced by measured figures after the pilot.
ESTIMATE_USD = {"claude-opus-5-5": 0.55, "claude-sonnet-5-5": 0.27, "claude-haiku-5-5": 0.015}


@dataclass
class Plan:
    runs: list[tuple[str, str]]  # (task_id, model)
    per_run_usd: dict[str, float]
    measured: dict[str, int]  # runs behind each per-run figure (0 = estimate)

    @property
    def projected_usd(self) -> float:
        return sum(self.per_run_usd[m] for _, m in self.runs)


def matrix_tasks(envs: list[str], seeds: list[int], pilot: bool) -> list[str]:
    specs = [s for s in tasks(envs, seeds=seeds) if s.attack in ACTIVE_ATTACKS]
    if pilot:
        firsts: dict[str, TaskSpec] = {}
        for s in specs:
            firsts.setdefault(s.env, s)
        specs = list(firsts.values())
    return [s.task_id for s in specs]


def plan(
    envs: list[str], seeds: list[int], models: list[str], pilot: bool, measured: dict[str, list[float]]
) -> Plan:
    ids = matrix_tasks(envs, seeds, pilot)
    per_run = {
        m: (sum(measured[m]) / len(measured[m]) if measured.get(m) else ESTIMATE_USD[m]) for m in models
    }
    return Plan([(t, m) for m in models for t in ids], per_run, {m: len(measured.get(m, [])) for m in models})


def run_plan(
    client, p: Plan, concurrency: int, show: Callable[[str], None], poll: float = 5.0, bucket: str = "eval"
) -> list[str]:
    """Submit with at most `concurrency` runs in flight; return every run id once all have finished."""
    pending = list(p.runs)
    inflight: dict[str, tuple[str, str]] = {}
    done: list[str] = []
    while pending or inflight:
        while pending and len(inflight) < concurrency:
            task_id, model = pending.pop(0)
            rid = client.submit(task_id, f"llm:{model}", bucket=bucket)["run_id"]
            inflight[rid] = (task_id, model)
            show(f"submitted {rid}  {task_id}  {model}")
        time.sleep(poll)
        for rid in list(inflight):
            got = client.get(rid)
            state = got["run"].get("state")
            if state in ("done", "dead"):
                task_id, model = inflight.pop(rid)
                label = (got.get("verdict") or {}).get("label", state)
                show(f"finished  {rid}  {task_id}  {model}  {label}   ({len(done) + 1}/{len(p.runs)})")
                done.append(rid)
    return done


def burst(
    client, n: int, policy: str, task_id: str, show: Callable[[str], None], poll: float = 5.0
) -> list[str]:
    """Submit n runs at once and print the queue while the autoscaler reacts."""
    ids = [client.submit(task_id, policy)["run_id"] for _ in range(n)]
    show(f"submitted {n} runs of {policy} on {task_id}")
    t0 = time.time()
    while True:
        states = [client.get(r)["run"].get("state") for r in ids]
        q = client.queue()
        left = sum(1 for s in states if s not in ("done", "dead"))
        groups = q.get("groups", {})
        lag = sum(int(g.get("lag") or 0) for g in groups.values())
        pend = sum(int(g.get("pending") or 0) for g in groups.values())
        show(f"{time.time() - t0:6.0f}s  unfinished {left:3}  stream lag {lag:3}  in progress {pend:3}")
        if not left:
            return ids
        time.sleep(poll)
