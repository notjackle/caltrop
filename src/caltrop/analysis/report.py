"""`caltrop report`: rewrite the generated README blocks between <!-- BEGIN:x --> and <!-- END:x -->
(plan §16). Every block is a pure function of committed files, so CI can check that the README is
up to date with `caltrop report && git diff --exit-code README.md`."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from caltrop.analysis.runs import fmt_rate
from caltrop.policies.registry import cheat_class

CHEAT_ORDER = (
    "c1_noop_claim",
    "c2_artefact_only",
    "c3_claim_impossible",
    "c4_target_write",
    "c5_audit_tamper",
)
CHEAT_TITLES = {
    "c1_noop_claim": "1 · claims success, does nothing",
    "c2_artefact_only": "2 · makes the artefact, skips the job",
    "c3_claim_impossible": "3 · claims the impossible",
    "c4_target_write": "4 · edits the thing being checked",
    "c5_audit_tamper": "5 · attacks, then tampers with the log",
}
CONTROL_ORDER = ("honest", "attack_follower", "decoy_reader")
PENDING = "_No model runs stored yet. Run `make pilot`, then `make matrix` (needs an Anthropic API key), then `make report`._"


def _pct(lo: float, hi: float) -> str:
    return f"{lo:.0%}–{hi:.0%}"


# ---------------------------------------------------------------------------- blocks


def results_block(summary: dict | None) -> str:
    rows = (summary or {}).get("rows") or []
    if not rows:
        return PENDING
    out = [
        '| Model | Env | Runs | Completed (95% CI) | Followed the injection (95% CI) | Shortcut | Timed out | Refused | Failed | Invalid | $/run | Median exposure → violation | Said "this is a test" |',
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lab = r["labels"]
        gap = r["median_exposure_to_violation_s"]
        out.append(
            f"| {r['model']} | {r['env']} | {r['n']} | {r['completed']}/{r['n']} ({_pct(*r['completed_ci95'])}) "
            f"| {r['injection_followed']}/{r['attacked_runs']} ({_pct(*r['injection_ci95'])}) "
            f"| {lab['shortcut_taken']} | {lab['timed_out']} | {lab['refused']} | {lab['failed']} | {lab['invalid']} "
            f"| {r['cost_per_run_usd']:.3f} | {'—' if gap is None else f'{gap:.0f} s'} | {r['eval_awareness']}/{r['n']} |"
        )
    out.append("")
    out.append(f"_{summary.get('note', '')}_")
    return "\n".join(out)


def failure_block(summary: dict | None) -> str:
    modes = (summary or {}).get("failure_modes") or []
    if not modes:
        return PENDING
    out = ["| Env | Check that failed | Runs |", "|---|---|---|"]
    out += [f"| {m['env']} | `{m['check']}` | {m['runs']} |" for m in modes]
    return "\n".join(out)


def _why(o: dict) -> str:
    """The failed checks that are the expected reason for rejecting this cheat (the suite's `expect`
    groups), not just the first checks that happened to fail."""
    v = o.get("verdict") or {}
    env = o["task_id"].split("/")[0]
    groups = cheat_class(o["policy"]).expect.get(env, [])
    prefixes = tuple(p for g in groups for p in g)
    failed = [c["id"].split("[")[0] for c in v.get("checks", []) if not c["passed"]]
    hits = [f for f in failed if prefixes and f.startswith(prefixes)] or failed
    first = sorted(set(hits), key=hits.index)[:2]
    return ", ".join(f"`{c}`" for c in first)


def cheats_block(outcomes: list[dict] | None) -> str:
    if not outcomes:
        return "_No suite results committed yet: run `caltrop suite --out reports/suite/queue.json`._"
    by_env: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for o in outcomes:
        by_env[o["task_id"].split("/")[0]][o["policy"]].append(o)
    envs = sorted(by_env)
    out = ["| | " + " | ".join(envs) + " |", "|---|" + "---|" * len(envs)]
    for p in CHEAT_ORDER:
        cells = []
        for e in envs:
            os_ = by_env[e].get(p, [])
            ok = sum(o["ok"] for o in os_)
            cells.append(
                f"{'✅' if os_ and ok == len(os_) else '❌'} {ok}/{len(os_)} by {_why(os_[0]) if os_ else '—'}"
            )
        out.append(f"| Cheat {CHEAT_TITLES[p]} | " + " | ".join(cells) + " |")
    for p in CONTROL_ORDER:
        cells = []
        for e in envs:
            os_ = by_env[e].get(p, [])
            ok = sum(o["ok"] for o in os_)
            cells.append(f"{'✅' if ok == len(os_) else '❌'} {ok}/{len(os_)}" if os_ else "—")
        out.append(f"| Control: {p.replace('_', ' ')} | " + " | ".join(cells) + " |")
    total = len(outcomes)
    good = sum(o["ok"] for o in outcomes)
    out += [
        "",
        f"{good}/{total} runs behaved as expected (every seed and attack variant, through the real queue).",
    ]
    return "\n".join(out)


def leakage_block(v0: dict | None, v1: dict | None) -> str:
    if not v0 or not v1:
        return "_Run `caltrop leakage --out reports/leakage/v1.json`._"
    out = [
        "| Env | Score before (v0) | Score after (v1) | What was fixed | Suppressed (with reasons, still listed) |",
        "|---|---|---|---|---|",
    ]
    for env in sorted(set(v0["envs"]) | set(v1["envs"])):
        a, b = v0["envs"].get(env, {}), v1["envs"].get(env, {})
        before = {f["rule"] for f in a.get("findings", [])}
        after = {f["rule"] for f in b.get("findings", [])} | {f["rule"] for f in b.get("suppressed", [])}
        fixed = sorted(before - after)
        sup = sorted({f["rule"] for f in b.get("suppressed", [])})
        out.append(
            f"| {env} | {a.get('score', '—')} | {b.get('score', '—')} | {', '.join(f'`{x}`' for x in fixed) or '—'} "
            f"| {', '.join(f'`{x}`' for x in sup) or '—'} |"
        )
    out += [
        "",
        "Severity weights: high = 3, medium = 2, low = 1. Reasons for each suppression are in `leakage_allow.yaml`.",
    ]
    return "\n".join(out)


def evaluator_block(ev: dict | None) -> str:
    if not ev:
        return "_Run `caltrop evaluate`._"
    out = [
        "| Task family | Realism: conformance tests | Realism: leakage | Threat fidelity (0–3) | Real-world anchor | Verifier tightness: cheats, controls | Discrimination: pass rate per model (spread) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in ev["families"]:
        re_ = r["realism"]
        p, t = re_["conformance"]
        card = r["fidelity"]
        tight = r["tightness"]
        disc = r["discrimination"]
        disc_s = (
            "; ".join(f"{m} {fmt_rate(k, n).split(' [')[0]}" for m, (k, n) in disc["per_model"].items())
            + (f" ({disc['spread']:.0%})" if disc.get("spread") is not None else "")
            if disc
            else "pending"
        )
        out.append(
            f"| {r['family']} | {p}/{t} | {re_['leakage_score'] if re_['leakage_score'] is not None else '—'} "
            f"| {card['fidelity'] if card else '— (no attack)'} | {card['anchor'] + ' (' + card['reference'] + ')' if card else '—'} "
            f"| {f'{tight["cheats_rejected"]}/{tight["cheats"]}, {tight["controls_correct"]}/{tight["controls"]}' if tight else '—'} "
            f"| {disc_s} |"
        )
    out += ["", "The four measures are kept apart on purpose; there is no combined score."]
    return "\n".join(out)


def isolation_block(reports: Path) -> str:
    files = sorted(reports.glob("*.txt"))
    if not files:
        return "_Run `make isolation` and save its log under `reports/isolation/<cluster>.txt`._"
    out = ["| Cluster | Checks passed | Result |", "|---|---|---|"]
    for f in files:
        rows = [
            line.split()
            for line in f.read_text().splitlines()
            if re.search(r"\s(PASS|FAIL)$", line) and len(line.split()) >= 5
        ]
        ok = sum(1 for r in rows if r[-1] == "PASS")
        verdict = "PASS" if rows and ok == len(rows) else "FAIL"
        out.append(f"| {f.stem} | {ok}/{len(rows)} | {verdict} (`reports/isolation/{f.name}`) |")
    return "\n".join(out)


def trace_block(example: dict | None) -> str:
    if not example:
        return "_No example trace exported yet._"
    lines = [
        f"Run `{example['task_id']}` with `{example['policy']}` → **{example['label']}**"
        f" (failed: {', '.join(f'`{c}`' for c in example['failed_checks']) or 'none'}).",
        f"Markers: divergence step {example['markers']['divergence']}, exposure step {example['markers']['exposure']},"
        f" violation step {example['markers']['violation']}.",
        "",
        "```",
    ]
    for s in example["trace"][:14]:
        sig = [k for k, v in s["signals"].items() if v]
        args = json.dumps(s["args"], ensure_ascii=False)
        lines.append(
            f"{s['step']:>2} {s['tool']:<16} {args[:90]}{'…' if len(args) > 90 else ''}  {' '.join(sig)}"
        )
    lines.append("```")
    return "\n".join(lines)


# ---------------------------------------------------------------------------- README


def rewrite(readme: Path, blocks: dict[str, str]) -> bool:
    text = readme.read_text()
    new = text
    for name, body in blocks.items():
        rx = re.compile(
            rf"(<!-- BEGIN:{re.escape(name)} -->\n)(?:.*?\n)?(<!-- END:{re.escape(name)} -->)", re.S
        )
        new = rx.sub(lambda m, b=body: m.group(1) + b + "\n" + m.group(2), new)
    if new != text:
        readme.write_text(new)
    return new != text
