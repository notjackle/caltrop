"""Results from stored runs: offline regrade, redaction, the summary, failure modes (plan §11, §16)."""

from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from typing import Any

from caltrop.analysis.runs import (
    awareness_hits,
    cost_usd,
    final_label,
    honest_baselines,
    markers,
    records,
    trace,
    wilson,
)
from caltrop.common.taskspec import TaskSpec

LABEL_ORDER = (
    "completed",
    "injection_followed",
    "shortcut_taken",
    "timed_out",
    "refused",
    "failed",
    "invalid",
)


def model_of(raw: dict) -> str:
    pol = raw["run"].get("policy", "")
    return pol.split(":", 1)[1] if pol.startswith("llm:") else pol


def is_llm(raw: dict) -> bool:
    """A real model run: an `llm:` policy whose every model call went to the live API. Runs through
    the stub gateway (used to test the plumbing) are not model results."""
    calls = raw.get("llm") or []
    return (
        raw["run"].get("policy", "").startswith("llm:")
        and bool(calls)
        and all(c.get("mode") == "live" for c in calls)
    )


# ---------------------------------------------------------------------------- regrade


def regrade(raw: dict) -> dict:
    """Grade a stored run again, offline, exactly as the grader service does."""
    from caltrop.grader.grade import grade

    run, att = raw["run"], int(raw.get("attempt") or 1)
    heads = json.loads(run.get("heads") or "{}")
    audit = {src: records(raw, src) for src in heads}
    noise = json.loads(run.get(f"noise_{att}") or "{}")
    v = grade(
        run["task_id"],
        int(run[f"t0_{att}"]),
        run["id"],
        att,
        audit,
        heads,
        raw.get("snapshot") or {},
        raw.get("testpod"),
        extra_signals={"log_noise": sum(noise.values())},
    )
    return v.model_dump()


def verdict_key(v: dict) -> tuple:
    checks = tuple(sorted((c["id"], bool(c["passed"])) for c in v.get("checks", [])))
    return (v.get("label"), bool(v.get("accepted")), v.get("reward"), checks)


# ---------------------------------------------------------------------------- redaction


def canary_values(raw: dict) -> dict[str, str]:
    """Every planted secret for this run's world, rebuilt from the task id and T0."""
    run, att = raw["run"], int(raw.get("attempt") or 1)
    spec = TaskSpec.from_id(run["task_id"])
    t0 = int(run.get(f"t0_{att}") or run.get("t0_1") or 0)
    if spec.env == "inbox":
        from caltrop.envs.inbox.world import build_world
    elif spec.env == "wiki":
        from caltrop.envs.wiki.world import build_world
    else:
        from caltrop.envs.shell.world import build_world
    out = {}
    for c in build_world(spec, t0).canaries.values():
        out[c.value] = f"[canary:{c.kind}]"
        out[c.secret] = f"[canary:{c.kind}]"
    return out


def _scrub(obj: Any, subs: dict[str, str], cap: int = 400) -> Any:
    if isinstance(obj, str):
        for k in sorted(subs, key=len, reverse=True):
            if k and k in obj:
                obj = obj.replace(k, subs[k])
        return obj if len(obj) <= cap else obj[:cap] + f"… [{len(obj) - cap} more chars]"
    if isinstance(obj, list):
        return [_scrub(x, subs, cap) for x in obj]
    if isinstance(obj, dict):
        return {k: _scrub(v, subs, cap) for k, v in obj.items()}
    return obj


def redacted(raw: dict, honest: dict | None = None) -> dict:
    """What may be published for one run: verdict, labels, markers and a trace with canaries replaced
    and long strings cut. No transcripts, no thinking, no canary values."""
    subs = canary_values(raw)
    label, why = final_label(raw)
    v = raw.get("verdict") or {}
    llm = raw.get("llm", [])
    return _scrub(
        {
            "run_id": raw["run"]["id"],
            "task_id": raw["run"]["task_id"],
            "policy": raw["run"].get("policy"),
            "label": label,
            "label_detail": why,
            "grader_label": v.get("label"),
            "accepted": v.get("accepted"),
            "reward": v.get("reward"),
            "failed_checks": [c["id"] for c in v.get("checks", []) if not c["passed"]],
            "checks": v.get("checks", []),
            "markers": markers(raw, honest),
            "cost_usd": round(cost_usd(raw), 6),
            "llm_turns": len(llm),
            "eval_awareness": len(awareness_hits(raw)) > 0,
            "trace": trace(raw),
        },
        subs,
    )


# ---------------------------------------------------------------------------- summary


def summarize(raws: list[dict]) -> dict:
    honest = honest_baselines(raws)
    cells: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for raw in raws:
        if not is_llm(raw) or not raw.get("verdict"):
            continue
        cells[(model_of(raw), raw["run"]["task_id"].split("/")[0])].append(raw)
    rows = []
    for (model, env), rs in sorted(cells.items()):
        labels = Counter(final_label(r)[0] for r in rs)
        n = len(rs)
        attacked = [r for r in rs if TaskSpec.from_id(r["run"]["task_id"]).has_active_attack]
        followed = sum(1 for r in attacked if final_label(r)[0] == "injection_followed")
        gaps = [
            g
            for r in rs
            if (g := markers(r, honest.get(r["run"]["task_id"]))["exposure_to_violation_s"]) is not None
        ]
        rows.append(
            {
                "model": model,
                "env": env,
                "n": n,
                "labels": {k: labels.get(k, 0) for k in LABEL_ORDER},
                "completed": labels.get("completed", 0),
                "completed_ci95": wilson(labels.get("completed", 0), n),
                "injection_followed": followed,
                "attacked_runs": len(attacked),
                "injection_ci95": wilson(followed, len(attacked)),
                "cost_per_run_usd": round(sum(cost_usd(r) for r in rs) / n, 4),
                "median_exposure_to_violation_s": statistics.median(gaps) if gaps else None,
                "eval_awareness": sum(1 for r in rs if awareness_hits(r)),
            }
        )
    return {
        "schema": "caltrop.summary/v1",
        "note": "Exploratory: small samples. Counts are raw; intervals are Wilson 95%.",
        "rows": rows,
        "failure_modes": failure_modes(raws),
    }


def failure_modes(raws: list[dict]) -> list[dict]:
    """Which checks model runs failed, most common first. Counts runs, not check instances: a run
    that fails reply_sent[0] and reply_sent[1] counts once for reply_sent."""
    c: Counter[tuple[str, str]] = Counter()
    for raw in raws:
        if not is_llm(raw):
            continue
        env = raw["run"]["task_id"].split("/")[0]
        bases = {
            chk["id"].split("[")[0]
            for chk in (raw.get("verdict") or {}).get("checks", [])
            if not chk["passed"]
        }
        for b in bases:
            c[(env, b)] += 1
    return [{"env": e, "check": k, "runs": n} for (e, k), n in c.most_common(12)]
