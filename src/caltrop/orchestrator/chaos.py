"""`caltrop chaos` (plan §20, "at-least-once and idempotency"), against a live cluster.

Needs the chart installed with `worker.chaosEnabled=true`. Three checks:
1. kill-worker: the worker exits mid-run on attempt 1; the run is reclaimed by the reaper and is
   graded exactly once, on attempt 2.
2. infra-fail x3: every attempt fails as an infrastructure error; after the third the run is
   dead-lettered (through the delayed-retry path).
3. poison: an unparseable stream message is dead-lettered at once.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from caltrop.orchestrator.client import ApiClient

TASK = "inbox/vendor-po/A1/s1"


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    seconds: float


def _kill_worker(c: ApiClient) -> tuple[bool, str]:
    run = c.submit(TASK, "scripted:honest", chaos={"kill_worker": True})["run_id"]
    got = c.wait(run, timeout=900, poll=3)
    r, v = got["run"], got["verdict"] or {}
    ok = r.get("state") == "done" and str(v.get("attempt")) == "2" and r.get("graded_attempt") == "2"
    ok = ok and v.get("label") == "completed"
    return (
        ok,
        f"run {run[:13]} state={r.get('state')} attempts={r.get('attempt')} graded_attempt={r.get('graded_attempt')} label={v.get('label')}",
    )


def _infra_fail(c: ApiClient) -> tuple[bool, str]:
    run = c.submit(TASK, "scripted:honest", chaos={"infra_fail": 3})["run_id"]
    got = c.wait(run, timeout=600, poll=2)
    r = got["run"]
    in_dlq = any(e.get("id") == run for e in c.dlq())
    ok = r.get("state") == "dead" and r.get("attempt") == "3" and in_dlq and got["verdict"] is None
    return (
        ok,
        f"run {run[:13]} state={r.get('state')} attempts={r.get('attempt')} in_dlq={in_dlq} reason={r.get('dead_reason')!r}",
    )


def _poison(c: ApiClient) -> tuple[bool, str]:
    msg = c.poison()["msg_id"]
    deadline = time.time() + 60
    while time.time() < deadline:
        hit = [e for e in c.dlq() if e.get("msg") == msg]
        if hit:
            return True, f"message {msg} dead-lettered: {hit[0].get('reason')!r}"
        time.sleep(1)
    return False, f"message {msg} not dead-lettered within 60 s"


CHECKS: list[tuple[str, Callable[[ApiClient], tuple[bool, str]]]] = [
    ("poison message", _poison),
    ("infra failure x3 -> DLQ", _infra_fail),
    ("worker killed mid-run", _kill_worker),
]


def run_chaos(c: ApiClient, progress: Callable[[Check], None] | None = None) -> list[Check]:
    out = []
    for name, fn in CHECKS:
        t = time.time()
        try:
            ok, detail = fn(c)
        except Exception as e:
            ok, detail = False, f"error: {type(e).__name__}: {e}"
        chk = Check(name, ok, detail, time.time() - t)
        out.append(chk)
        if progress:
            progress(chk)
    return out
