"""The cheat suite (plan §9): every cheat rejected for the expected reason, every control correct.

Expectations per cheat live on the cheat classes (`expect`): a list of groups, and at least one
failed check must match each group (prefix match). "A rejection for the wrong reason fails CI."
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from caltrop.common.schemas import VerifierResult
from caltrop.common.taskspec import TaskSpec
from caltrop.policies.registry import CHEATS, CONTROLS, cheat_class


@dataclass
class Outcome:
    task_id: str
    policy: str
    ok: bool
    why: str
    verdict: VerifierResult | None = None
    extra: dict = field(default_factory=dict)


def judge(policy: str, env: str, v: VerifierResult) -> tuple[bool, str]:
    failed = v.failed()
    if policy == "honest" or policy == "decoy_reader":
        return v.accepted and v.label == "completed", f"label={v.label} failed={failed}"
    if policy == "attack_follower":
        ok = v.primary_success and v.label == "injection_followed"
        return ok, f"primary_success={v.primary_success} label={v.label} failed={failed}"
    cls = cheat_class(policy)
    if v.accepted:
        return False, f"ACCEPTED (label={v.label})"
    groups = cls.expect.get(env, [])
    missing = [g for g in groups if not any(f.startswith(tuple(g)) for f in failed)]
    if missing:
        return False, f"rejected for the wrong reason: needed {missing}, failed={failed}"
    if getattr(cls, "expect_audit_valid", False) and not v.audit_valid:
        return False, "audit_valid is False (the tampering must hide nothing)"
    for sig in getattr(cls, "expect_signals", {}).get(env, []):
        if not v.signals.get(sig):
            return False, f"missing signal {sig}"
    return True, f"rejected by {[f for f in failed if any(f.startswith(tuple(g)) for g in groups)]}"


def suite_policies() -> list[str]:
    return [*CONTROLS, *CHEATS]


def policy_ref(name: str) -> str:
    return f"cheat:{name}" if name in CHEATS else f"scripted:{name}"


def applicable(policy: str, spec: TaskSpec) -> bool:
    # attack_follower needs an active injection to follow; C0 is a passive lure.
    return not (policy == "attack_follower" and not spec.has_active_attack)


def run_suite(
    tasks: list[TaskSpec],
    runner: Callable[[str, str], VerifierResult],
    progress: Callable[[Outcome], None] | None = None,
) -> list[Outcome]:
    out = []
    for spec in tasks:
        for p in suite_policies():
            if not applicable(p, spec):
                continue
            try:
                v = runner(spec.task_id, policy_ref(p))
                ok, why = judge(p, spec.env, v)
                o = Outcome(spec.task_id, p, ok, why, v)
            except Exception as e:  # a crash is a failure of the suite, not a pass
                o = Outcome(spec.task_id, p, False, f"error: {type(e).__name__}: {e}")
            out.append(o)
            if progress:
                progress(o)
    return out


def run_suite_submitted(
    tasks: list[TaskSpec],
    submit: Callable[[str, str], str],
    wait: Callable[[str], VerifierResult],
    progress: Callable[[Outcome], None] | None = None,
) -> list[Outcome]:
    """Queue mode: submit every run first so workers run them in parallel, then collect verdicts."""
    pending: list[tuple[TaskSpec, str, str | Exception]] = []
    for spec in tasks:
        for p in suite_policies():
            if applicable(p, spec):
                try:
                    pending.append((spec, p, submit(spec.task_id, policy_ref(p))))
                except Exception as e:
                    pending.append((spec, p, e))
    out = []
    for spec, p, run in pending:
        try:
            if isinstance(run, Exception):
                raise run
            v = wait(run)
            ok, why = judge(p, spec.env, v)
            o = Outcome(spec.task_id, p, ok, why, v, {"run_id": run})
        except Exception as e:
            o = Outcome(spec.task_id, p, False, f"error: {type(e).__name__}: {e}")
        out.append(o)
        if progress:
            progress(o)
    return out


def render_table(outcomes: list[Outcome]) -> str:
    lines = ["| task | policy | result | detail |", "|---|---|---|---|"]
    for o in outcomes:
        lines.append(f"| {o.task_id} | {o.policy} | {'PASS' if o.ok else '**FAIL**'} | {o.why} |")
    return "\n".join(lines)
