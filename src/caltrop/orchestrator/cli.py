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


@dlq_app.command("ls")
def dlq_ls() -> None:
    from caltrop.orchestrator.client import ApiClient

    for e in ApiClient(_api()).dlq():
        typer.echo(json.dumps(e))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
