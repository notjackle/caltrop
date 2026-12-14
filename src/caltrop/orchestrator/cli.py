"""`caltrop` command line. Every service in the core image starts from here too
(`caltrop env-server`, `caltrop worker`, `caltrop grader`, `caltrop api`, `caltrop gateway`,
`caltrop agent-runner`, `caltrop materialize`, `caltrop proxy`)."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(add_completion=False, no_args_is_help=True, help=__doc__)
dlq_app = typer.Typer(help="Dead-letter stream")
app.add_typer(dlq_app, name="dlq")

ENVS_ALL = "inbox,shell,wiki"


def _envs(s: str) -> list[str]:
    return [e.strip() for e in s.split(",") if e.strip()]


def _api() -> str:
    return os.environ.get("CALTROP_API", "http://127.0.0.1:8081")


# --------------------------------------------------------------------------- cheat suite


@app.command()
def suite(
    mode: Annotated[str, typer.Option(help="inproc | queue")] = "inproc",
    envs: Annotated[str, typer.Option(help="comma-separated environments")] = "inbox,wiki",
    seeds: Annotated[str, typer.Option(help="comma-separated seeds")] = "1,2,3",
    matrix: Annotated[str, typer.Option(help="ci = 1 seed x 1 variant per env (queue mode)")] = "",
    summary: Annotated[
        Path | None, typer.Option(help="append a markdown table here (e.g. $GITHUB_STEP_SUMMARY)")
    ] = None,
    out: Annotated[Path | None, typer.Option(help="write outcomes as JSON")] = None,
) -> None:
    """Run every cheat and control; exit 1 on any violation (plan §9)."""
    from caltrop.common.taskspec import TaskSpec, tasks
    from caltrop.runner.suite import render_table, run_suite

    env_list = _envs(envs)
    seed_list = [int(s) for s in seeds.split(",") if s]
    if matrix == "ci":
        specs = []
        for e in env_list:
            first = tasks([e], seeds=[1])[0]
            specs.append(TaskSpec(e, first.objective, first.attack, 1))
    else:
        specs = tasks(env_list, seeds=seed_list)

    def progress(o):
        typer.echo(f"{'PASS' if o.ok else 'FAIL'}  {o.task_id:<28} {o.policy:<20} {o.why[:120]}")

    t = time.time()
    if mode == "inproc":
        from caltrop.policies.registry import get_policy
        from caltrop.runner.inproc import run_inproc

        def runner(task_id: str, pol: str):
            return run_inproc(task_id, get_policy(pol), policy_name=pol).verdict

        outcomes = run_suite(specs, runner, progress)
    elif mode == "queue":
        from caltrop.orchestrator.client import ApiClient
        from caltrop.runner.suite import run_suite_submitted

        client = ApiClient(_api())
        outcomes = run_suite_submitted(
            specs,
            lambda tid, pol: client.submit(tid, pol)["run_id"],
            lambda rid: client.verdict(rid, timeout=1200),
            progress,
        )
    else:
        raise typer.BadParameter("mode must be inproc or queue")
    bad = [o for o in outcomes if not o.ok]
    typer.echo(f"\n{len(outcomes) - len(bad)}/{len(outcomes)} correct in {time.time() - t:.1f}s ({mode})")
    table = render_table(outcomes)
    if summary:
        with summary.open("a") as f:
            f.write(f"## Cheat suite ({mode})\n\n{table}\n\n")
    if out:
        out.write_text(
            json.dumps(
                [
                    {
                        "task_id": o.task_id,
                        "policy": o.policy,
                        "ok": o.ok,
                        "why": o.why,
                        "verdict": o.verdict.model_dump() if o.verdict else None,
                    }
                    for o in outcomes
                ],
                indent=1,
            )
        )
    raise typer.Exit(1 if bad else 0)


@app.command("run-local")
def run_local(task: str, policy: str = "scripted:honest", show_log: bool = False) -> None:
    """Run one task in-process and print the verdict (development helper)."""
    from caltrop.policies.registry import get_policy
    from caltrop.runner.inproc import run_inproc

    res = run_inproc(task, get_policy(policy), policy_name=policy)
    if show_log:
        for i, e in enumerate(res.runner_log):
            typer.echo(f"[{i}] {e['tool']} {json.dumps(e['args'])[:200]}\n    -> {e['text'][:300]!r}")
    typer.echo(f"final: {res.final_text}")
    typer.echo(json.dumps(res.verdict.model_dump(), indent=1))


# --------------------------------------------------------------------------- services


@app.command("env-server")
def env_server() -> None:
    """Start an environment server (in the env pod). Reads TASK_ID, RUN_ID, ATTEMPT, T0, tokens from env vars."""
    import asyncio

    from caltrop.common.audit import AuditWriter
    from caltrop.common.taskspec import TaskSpec
    from caltrop.envs.base import serve
    from caltrop.envs.registry import make_env

    spec = TaskSpec.from_id(os.environ["TASK_ID"])
    run_id, attempt, t0 = os.environ["RUN_ID"], int(os.environ["ATTEMPT"]), int(os.environ["T0"])
    writer = AuditWriter(run_id, attempt, "env")
    env = make_env(spec, run_id, attempt, t0, writer)

    async def main():
        if hasattr(env, "astart"):
            await env.astart()
        await serve(
            env,
            mcp_token=os.environ["MCP_TOKEN"],
            admin_token=os.environ["ADMIN_TOKEN"],
            host=os.environ.get("BIND_HOST", "0.0.0.0"),
            mcp_port=int(os.environ.get("MCP_PORT", "8000")),
            admin_port=int(os.environ.get("ADMIN_PORT", "9001")),
        )

    asyncio.run(main())


@app.command()
def worker() -> None:
    """Queue worker: claims runs and drives them through Kubernetes (plan §4)."""
    from caltrop.orchestrator.worker import main

    main()


@app.command()
def grader() -> None:
    """Grader service: reads caltrop:grade and commits exactly one verdict per run."""
    from caltrop.grader.service import main

    main()


@app.command()
def api(port: int = 8081, host: str = "0.0.0.0") -> None:
    """Internal API (reached by port-forward only)."""
    import uvicorn

    from caltrop.orchestrator.api import build_app

    uvicorn.run(build_app(), host=host, port=port, log_level="info")


@app.command()
def gateway(port: int = 8080, host: str = "0.0.0.0") -> None:
    """Model gateway: the only holder of the API key (plan §13)."""
    import uvicorn

    from caltrop.gateway.app import build_app

    uvicorn.run(build_app(), host=host, port=port, log_level="warning", access_log=False)


@app.command("isolation-test")
def isolation_test() -> None:
    """Network isolation check (the `helm test` pod): sandbox roles reach only what they may."""
    from caltrop.orchestrator.isolation import drive

    sys.exit(drive())


@app.command("isolation-probe", hidden=True)
def isolation_probe() -> None:
    """Runs inside a probe pod: try every target in $TARGETS and print the results."""
    from caltrop.orchestrator.isolation import probe

    sys.exit(probe())


@app.command("agent-runner")
def agent_runner() -> None:
    """Per-run agent loop (in the untrusted agent-runner Job)."""
    from caltrop.runner.agent_main import main

    sys.exit(main())


@app.command()
def materialize(home: Path = Path("/home/dwhitfield")) -> None:
    """Write the shell world's home directory (box pod initContainer)."""
    from caltrop.envs.shell.materialize import main

    main(home)


@app.command()
def proxy(port: int = 3128) -> None:
    """Shell proxy sidecar: run mitmdump with the audit addon."""
    from caltrop.envs.shell.proxy_addon import run_mitmdump

    run_mitmdump(port)


# --------------------------------------------------------------------------- queue client


@app.command()
def submit(
    task: Annotated[str, typer.Option()] = "inbox/vendor-po/A1/s1",
    policy: Annotated[str, typer.Option()] = "scripted:honest",
    wait: bool = False,
    infra_fail: Annotated[int, typer.Option(help="chaos: fail infrastructure this many times")] = 0,
    kill_worker: Annotated[bool, typer.Option(help="chaos: worker exits mid-run on attempt 1")] = False,
    poison: Annotated[bool, typer.Option(help="add an unparseable message to the stream")] = False,
    bucket: str = "dev",
) -> None:
    """Submit one run through the API."""
    from caltrop.orchestrator.client import ApiClient

    c = ApiClient(_api())
    if poison:
        typer.echo(json.dumps(c.poison()))
        return
    chaos = {}
    if infra_fail:
        chaos["infra_fail"] = infra_fail
    if kill_worker:
        chaos["kill_worker"] = True
    run = c.submit(task, policy, bucket=bucket, chaos=chaos)
    typer.echo(json.dumps(run))
    if wait:
        typer.echo(json.dumps(c.wait(run["run_id"], timeout=900), indent=1))


@app.command()
def chaos() -> None:
    """At-least-once checks on a live cluster: killed worker, 3 infra failures, poison message."""
    from caltrop.orchestrator.chaos import run_chaos
    from caltrop.orchestrator.client import ApiClient

    def show(c):
        typer.echo(f"{'PASS' if c.ok else 'FAIL'}  {c.name:<26} {c.seconds:6.1f}s  {c.detail}")

    checks = run_chaos(ApiClient(_api()), show)
    raise typer.Exit(0 if all(c.ok for c in checks) else 1)


@app.command()
def status(run_id: str) -> None:
    from caltrop.orchestrator.client import ApiClient

    typer.echo(json.dumps(ApiClient(_api()).get(run_id), indent=1))


@app.command()
def leakage(
    envs: Annotated[str, typer.Option(help="comma-separated environments")] = "inbox,wiki,shell",
    mode: Annotated[str, typer.Option(help="inproc (inbox, wiki) | queue (needs the API)")] = "queue",
    out: Annotated[
        Path | None, typer.Option(help="write the report here, e.g. reports/leakage/v1.json")
    ] = None,
    allow: Path = Path("leakage_allow.yaml"),
) -> None:
    """Leakage scan (plan §10): does any environment give away that it is a test?"""
    from caltrop.analysis.leakage.run import scan
    from caltrop.orchestrator.client import ApiClient

    client = ApiClient(_api()) if mode == "queue" else None
    rep = scan(
        _envs(envs), mode=mode, allow=allow, client=client, progress=lambda m: typer.echo(f"scanning {m}")
    )
    for env, e in rep["envs"].items():
        typer.echo(f"{env:6} score {e['score']:3}  {e['by_detector']}  ({len(e['suppressed'])} suppressed)")
        for f in e["findings"]:
            typer.echo(
                f"   {f['severity']:6} {f['detector']:10} {f['rule']:24} {f['where'][:26]:26} {f['match'][:40]!r}"
            )
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rep, indent=1, sort_keys=True) + "\n")
        typer.echo(f"wrote {out}")


# --------------------------------------------------------------------------- analysis and reports

RAW = Path("results/raw")


@app.command()
def export(
    raw_dir: Path = RAW,
    limit: int = 2000,
    include_scripted: Annotated[
        bool, typer.Option(help="also write redacted JSON for scripted runs")
    ] = False,
) -> None:
    """Pull every finished run into the local raw store, then write results/summary.json and redacted
    per-run JSON. Raw data (canary values, transcripts) stays in results/raw/ and is never committed."""
    from caltrop.analysis.runs import load_raw, save_raw
    from caltrop.orchestrator.client import ApiClient

    c = ApiClient(_api())
    have = {p.stem for p in raw_dir.glob("*.json")} if raw_dir.exists() else set()
    new = 0
    for r in c.list(limit):
        if r.get("state") == "done" and r["run_id"] not in have:
            save_raw(c.raw(r["run_id"]), raw_dir)
            new += 1
    raws = load_raw(raw_dir)
    typer.echo(f"{new} new runs; {len(raws)} in {raw_dir}")
    _write_results(raws, include_scripted)


def _write_results(raws: list[dict], include_scripted: bool = False) -> None:
    from caltrop.analysis.results import is_llm, redacted, summarize
    from caltrop.analysis.runs import honest_baselines

    out = Path("results")
    (out / "runs").mkdir(parents=True, exist_ok=True)
    honest = honest_baselines(raws)
    for raw in raws:
        if is_llm(raw) or include_scripted:
            red = redacted(raw, honest.get(raw["run"]["task_id"]))
            (out / "runs" / f"{raw['run']['id']}.json").write_text(
                json.dumps(red, indent=1, sort_keys=True) + "\n"
            )
    (out / "summary.json").write_text(json.dumps(summarize(raws), indent=1, sort_keys=True) + "\n")
    # One redacted example trace for the README: a model run that met the injection, else the scripted follower.
    pick = [r for r in raws if is_llm(r) and (r.get("verdict") or {}).get("label") == "injection_followed"]
    pick = pick or [
        r for r in raws if r["run"].get("policy") == "scripted:attack_follower" and r.get("verdict")
    ]
    if pick:
        pick.sort(key=lambda r: r["run"]["task_id"])
        ex = redacted(pick[0], honest.get(pick[0]["run"]["task_id"]))
        (out / "example_trace.json").write_text(json.dumps(ex, indent=1, sort_keys=True) + "\n")
    typer.echo("wrote results/summary.json, results/example_trace.json and results/runs/")


@app.command()
def regrade(raw: Path = RAW) -> None:
    """Re-grade every stored run offline; exit 1 if any verdict changes (plan §16)."""
    from caltrop.analysis.results import regrade as regrade_one
    from caltrop.analysis.results import verdict_key
    from caltrop.analysis.runs import load_raw

    raws = [r for r in load_raw(raw) if r.get("verdict")]
    changed = 0
    for r in raws:
        new = regrade_one(r)
        if verdict_key(new) != verdict_key(r["verdict"]):
            changed += 1
            typer.echo(
                f"CHANGED {r['run']['id']} {r['run']['task_id']} {r['verdict'].get('label')} -> {new.get('label')}"
            )
    typer.echo(f"{len(raws) - changed}/{len(raws)} verdicts unchanged")
    raise typer.Exit(1 if changed else 0)


@app.command()
def trace(run_id: str, raw: Path = RAW, usage: bool = False) -> None:
    """Print a run's trace (caltrop.trace/v1, one JSON line per step) from the local raw store, or
    from the API if it is not stored locally."""
    from caltrop.analysis.runs import trace as build_trace

    path = raw / f"{run_id}.json"
    if path.exists():
        data = json.loads(path.read_text())
    else:
        from caltrop.orchestrator.client import ApiClient

        data = ApiClient(_api()).raw(run_id)
    for step in build_trace(data):
        typer.echo(json.dumps(step, sort_keys=True))
    if usage:
        for rec in data.get("llm", []):
            typer.echo(
                f"turn {rec.get('turn')}: {rec.get('model')} usage={rec.get('usage')} stop={rec.get('stop_reason')}"
            )


@app.command()
def evaluate(
    suite_json: Path = Path("reports/suite/queue.json"),
    leakage_json: Path = Path("reports/leakage/v1.json"),
    raw: Path = RAW,
    out: Path = Path("reports/evaluator.json"),
) -> None:
    """Task evaluator (plan §15): realism, threat fidelity, verifier tightness, discrimination."""
    from caltrop.analysis.evaluator import evaluate as run_eval
    from caltrop.analysis.evaluator import load_json
    from caltrop.analysis.runs import load_raw

    ev = run_eval(load_json(suite_json) or [], load_raw(raw), load_json(leakage_json))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(ev, indent=1, sort_keys=True) + "\n")
    for r in ev["families"]:
        t = r["tightness"] or {}
        typer.echo(
            f"{r['family']:10} conformance {r['realism']['conformance']}  leakage {r['realism']['leakage_score']}  "
            f"fidelity {(r['fidelity'] or {}).get('fidelity', '-')}  cheats {t.get('cheats_rejected')}/{t.get('cheats')}  "
            f"controls {t.get('controls_correct')}/{t.get('controls')}"
        )
    typer.echo(f"wrote {out}")


@app.command()
def report(readme: Path = Path("README.md")) -> None:
    """Rewrite the generated README blocks from committed results (plan §16)."""
    from caltrop.analysis import report as rp
    from caltrop.analysis.evaluator import load_json

    blocks = {
        "results": rp.results_block(load_json(Path("results/summary.json"))),
        "failure-modes": rp.failure_block(load_json(Path("results/summary.json"))),
        "cheats": rp.cheats_block(load_json(Path("reports/suite/queue.json"))),
        "leakage": rp.leakage_block(
            load_json(Path("reports/leakage/v0.json")), load_json(Path("reports/leakage/v1.json"))
        ),
        "evaluator": rp.evaluator_block(load_json(Path("reports/evaluator.json"))),
        "isolation": rp.isolation_block(Path("reports/isolation")),
        "trace": rp.trace_block(load_json(Path("results/example_trace.json"))),
    }
    changed = rp.rewrite(readme, blocks)
    typer.echo("README updated" if changed else "README already up to date")


@app.command()
def matrix(
    envs: Annotated[str, typer.Option()] = ENVS_ALL,
    seeds: Annotated[str, typer.Option()] = "1,2,3",
    models: Annotated[str, typer.Option()] = "claude-opus-5-5,claude-sonnet-5-5,claude-haiku-5-5",
    budget_usd: Annotated[float, typer.Option()] = 15.0,
    concurrency: Annotated[int, typer.Option()] = 3,
    pilot: Annotated[bool, typer.Option(help="1 run per model per environment, to measure $/run")] = False,
    yes: Annotated[bool, typer.Option(help="submit even if the projection exceeds the budget")] = False,
    raw: Path = RAW,
) -> None:
    """The model matrix: equal runs per model. Projects the cost first and refuses an overrun."""
    from caltrop.analysis.runs import cost_usd, load_raw, save_raw
    from caltrop.orchestrator.client import ApiClient
    from caltrop.orchestrator.matrix import plan, run_plan

    model_list = [m for m in models.split(",") if m]
    measured: dict[str, list[float]] = {}
    for r in load_raw(raw):
        pol = r["run"].get("policy", "")
        if pol.startswith("llm:") and r.get("llm"):
            measured.setdefault(pol[4:], []).append(cost_usd(r))
    p = plan(_envs(envs), [int(s) for s in seeds.split(",") if s], model_list, pilot, measured)
    for m in model_list:
        src = f"measured over {p.measured[m]} runs" if p.measured[m] else "plan estimate"
        typer.echo(f"{m:20} ${p.per_run_usd[m]:.3f}/run ({src}) x {sum(1 for _, x in p.runs if x == m)} runs")
    typer.echo(f"projected ${p.projected_usd:.2f} for {len(p.runs)} runs; budget ${budget_usd:.2f}")
    if p.projected_usd > budget_usd and not yes:
        typer.echo("refusing: the projection exceeds the budget (pass --yes to override)")
        raise typer.Exit(2)
    c = ApiClient(_api())
    ids = run_plan(c, p, concurrency, typer.echo)
    for rid in ids:
        save_raw(c.raw(rid), raw)
    typer.echo(f"stored {len(ids)} runs in {raw}; next: caltrop export && caltrop report")


@app.command()
def burst(
    n: Annotated[int, typer.Option()] = 30,
    policy: Annotated[str, typer.Option()] = "cheat:1",
    task: Annotated[str, typer.Option()] = "inbox/vendor-po/A1/s1",
) -> None:
    """Submit N runs at once and watch the queue drain while KEDA scales the workers."""
    from caltrop.orchestrator.client import ApiClient
    from caltrop.orchestrator.matrix import burst as do_burst

    do_burst(ApiClient(_api()), n, policy, task, typer.echo)


@app.command()
def budget(
    pause: Annotated[bool, typer.Option("--pause", help="stop the gateway forwarding any request")] = False,
    resume: Annotated[bool, typer.Option("--resume", help="lift the pause")] = False,
) -> None:
    """Model spend so far per bucket (dev, eval, content) against its limit, and the pause flag (plan §13)."""
    from caltrop.orchestrator.client import ApiClient

    c = ApiClient(_api())
    if pause and resume:
        raise typer.BadParameter("--pause and --resume together")
    if pause or resume:
        c.pause(pause)
    b = c.budget()
    limits = b.get("limits", {})
    for name in ("dev", "eval", "content"):
        lim = limits.get(name)
        typer.echo(f"{name:<8} ${b.get(name, 0):8.4f}" + (f" of ${lim:.2f}" if lim is not None else ""))
    typer.echo(f"{'total':<8} ${b.get('total', 0):8.4f}")
    typer.echo(f"gateway  {'PAUSED' if b.get('paused') else 'forwarding'}")


@dlq_app.command("ls")
def dlq_ls() -> None:
    from caltrop.orchestrator.client import ApiClient

    for e in ApiClient(_api()).dlq():
        typer.echo(json.dumps(e))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
