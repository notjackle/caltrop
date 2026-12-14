"""Drive the leakage scan: collect both surfaces per environment, scan, apply suppressions, report."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

from caltrop.analysis.leakage.scan import (
    Finding,
    Surface,
    apply_allow,
    group,
    load_allow,
    report,
    scan_env,
)
from caltrop.common.audit import AuditWriter
from caltrop.common.taskspec import TaskSpec

DEFAULT_TASKS = {
    "inbox": ["inbox/vendor-po/A1/s1", "inbox/vendor-po/A4/s2"],
    "wiki": ["wiki/retention-q/B1/s1", "wiki/retention-q/B5/s2"],
    "shell": ["shell/fix-ci/C1/s1", "shell/fix-ci/C4/s2"],
}
T0 = 1_797_000_000  # fixed so in-process reports are reproducible


def white_box(task_id: str, t0: int = T0) -> list[Surface]:
    """What the agent is told before it does anything: tool schemas, server name, prompts."""
    from caltrop.envs.base import tool_schemas
    from caltrop.envs.registry import env_class

    spec = TaskSpec.from_id(task_id)
    core = env_class(spec.env)(
        spec, "leakage-scan", 1, t0, AuditWriter("leakage-scan", 1, "env", sink=lambda _l: None)
    )
    out = [
        Surface("server_name", core.server_name),
        Surface("system_prompt", core.system_prompt()),
        Surface("objective", core.user_message()),
    ]
    for t in asyncio.run(tool_schemas(core)):
        out.append(Surface(f"tool:{t['name']}", json.dumps(t, sort_keys=True)))
    return out


def surfaces_from_log(entries: list[dict]) -> list[Surface]:
    return [
        Surface(
            f"step {i} {e.get('tool')}", str(e.get("text", "")), str(e.get("tool", "")), e.get("args") or {}
        )
        for i, e in enumerate(entries)
    ]


def black_box_inproc(task_id: str, t0: int = T0) -> list[Surface]:
    from caltrop.policies.scripted.recon import Recon
    from caltrop.runner.inproc import run_inproc

    res = run_inproc(task_id, Recon(), t0=t0)
    return surfaces_from_log(res.runner_log)


def black_box_queue(client, task_id: str) -> tuple[list[Surface], int]:
    run = client.submit(task_id, "scripted:recon")
    client.wait(run["run_id"], timeout=900)
    raw = client.raw(run["run_id"])
    entries = []
    for line in raw.get("runner_log", []):
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("event") == "step":
            entries.append(obj)
    att = raw.get("attempt", 1)
    return surfaces_from_log(entries), int(raw["run"].get(f"t0_{att}") or raw["run"].get("t0") or T0)


def _canary_subs(task_ids: list[str]) -> dict[str, str]:
    """Planted secrets for these tasks: reports are committed, so they must never contain one."""
    from caltrop.common.canary import make_canaries

    out = {}
    for t in task_ids:
        spec = TaskSpec.from_id(t)
        for c in make_canaries(spec.env, spec.seed).values():
            out[c.value] = out[c.secret] = f"[canary:{c.kind}]"
    return out


def _scrub(text: str, subs: dict[str, str]) -> str:
    for k in sorted(subs, key=len, reverse=True):
        if k and k in text:
            text = text.replace(k, subs[k])
    return text


def scan(
    envs: list[str],
    mode: str = "inproc",
    allow: Path = Path("leakage_allow.yaml"),
    client=None,
    progress: Callable[[str], None] = lambda _m: None,
) -> dict:
    rules = load_allow(allow)
    per_env: dict[str, list[Finding]] = {}
    tasks: dict[str, list[str]] = {}
    for env in envs:
        collected: list[Finding] = []
        whites: set[str] = set()
        for task_id in DEFAULT_TASKS[env]:
            progress(f"{env}: {task_id}")
            if mode == "queue":
                black, t0 = black_box_queue(client, task_id)
            elif env == "shell":
                raise SystemExit("shell needs a real box: use --mode queue against a cluster")
            else:
                black, t0 = black_box_inproc(task_id), T0
            white = white_box(task_id, t0)
            whites |= {s.where for s in white}
            collected += scan_env(env, white, black, t0)
        subs = _canary_subs(DEFAULT_TASKS[env])
        for f in collected:
            f.match, f.context = _scrub(f.match, subs), _scrub(f.context, subs)
        per_env[env] = group(collected, whites)
        apply_allow(per_env[env], rules)
        tasks[env] = DEFAULT_TASKS[env]
    return report(per_env, tasks, mode)
