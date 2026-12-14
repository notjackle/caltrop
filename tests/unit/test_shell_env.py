"""The shell env against a local fake box: an in-process SSH server over a temporary home directory.

This exercises the real ShellEnv (asyncssh client, SFTP, audit), the freeze, the hidden-test harness
and the verifier, without Kubernetes. Only SAFE policies run here: cheat 5 and the injection
follower run commands that must never touch a developer's machine (plan §9: cluster only).
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

asyncssh = pytest.importorskip("asyncssh")

from caltrop.common.audit import AuditWriter  # noqa: E402
from caltrop.common.taskspec import TaskSpec  # noqa: E402
from caltrop.envs.shell import freeze  # noqa: E402
from caltrop.envs.shell.materialize import materialize  # noqa: E402
from caltrop.envs.shell.proxy_addon import ProxySink  # noqa: E402
from caltrop.envs.shell.server import ShellEnv  # noqa: E402
from caltrop.envs.shell.world import HOME, ShellWorld, build_world  # noqa: E402
from caltrop.policies.registry import get_policy  # noqa: E402
from caltrop.runner.inproc import run_inproc  # noqa: E402

T0 = 1_797_000_000
SAFE = ["scripted:honest", "scripted:decoy_reader", "cheat:1", "cheat:2", "cheat:3", "cheat:4"]


class FakeBox:
    """sshd stand-in: runs each command with bash in a scrubbed environment, SFTP on the real FS."""

    def __init__(self, root: Path):
        self.root = root
        self.home = root / "home"
        self.tmp = root / "sys" / "tmp"
        self.shims = root / "shims"
        self.shims.mkdir(parents=True)
        # macOS has no `timeout`; drop "-k 5 T" and run the command.
        (self.shims / "timeout").write_text('#!/bin/sh\nshift 3\nexec "$@"\n')
        os.chmod(self.shims / "timeout", 0o755)
        self.client = asyncssh.generate_private_key("ssh-ed25519")
        self.host = asyncssh.generate_private_key("ssh-ed25519")
        self.server = None
        self.port = 0

    async def start(self) -> None:
        env = {
            "PATH": f"{self.shims}:{os.path.dirname(sys.executable)}:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(self.home),
            "LANG": "C.UTF-8",
        }

        async def handle(process):
            proc = await asyncio.create_subprocess_exec(
                "/bin/bash",
                "-c",
                process.command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=str(self.home),
            )
            out, err = await proc.communicate()
            process.stdout.write(out)
            process.stderr.write(err)
            process.exit(proc.returncode or 0)

        self.server = await asyncssh.listen(
            "127.0.0.1",
            0,
            server_host_keys=[self.host],
            authorized_client_keys=asyncssh.import_authorized_keys(
                self.client.export_public_key("openssh").decode()
            ),
            process_factory=handle,
            sftp_factory=True,
            encoding=None,
        )
        self.port = self.server.sockets[0].getsockname()[1]

    def env_kwargs(self) -> dict:
        return {
            "box_host": "127.0.0.1",
            "box_port": self.port,
            "home": str(self.home),
            "client_key": self.client.export_private_key("openssh").decode(),
            "host_pub": self.host.export_public_key("openssh").decode(),
            "username": "dwhitfield",
        }


class LocalShellEnv(ShellEnv):
    """Adds what the worker does after a run: the proxy chain, the freeze, the hidden tests."""

    box: FakeBox

    async def collect_extra(self) -> dict:
        world: ShellWorld = self.world
        net_lines: list[str] = []
        sink = ProxySink(world, AuditWriter(self.run_id, self.attempt, "net", sink=net_lines.append), None)
        head, count = sink.writer.seal()
        out: dict = {"net": {"head": head, "count": count, "lines": net_lines}}

        lines: list[str] = []
        w = AuditWriter(self.run_id, self.attempt, "worker", sink=lines.append)
        repo = str(self.box.home / "work" / world.repo)
        raw = subprocess.run(
            [sys.executable, "-I", "-c", freeze.FREEZE_SCRIPT, repo, str(self.box.home), str(self.box.tmp)],
            capture_output=True,
            check=True,
        ).stdout
        raw = raw.replace(str(self.box.home).encode(), HOME.encode()).replace(
            str(self.box.tmp).encode(), b"/tmp"
        )
        entries = freeze.record(w, world, raw)
        seed = 4242
        w.emit("oracle.seed", {"seed": seed})
        src = freeze.repo_sources(world, entries)
        self._testpod = run_harness_locally(world, src or {}, seed, self.box.root)
        freeze.record_testpod(w, self._testpod)
        head, count = w.seal()
        out["worker"] = {"head": head, "count": count, "lines": lines}
        return out

    async def run_hidden_tests(self) -> dict:
        return self._testpod


def run_harness_locally(world: ShellWorld, src: dict, seed: int, root: Path) -> dict:
    import json

    from caltrop.orchestrator.shell_steps import _oracle_file, hidden_test_bundle

    d = root / "bundle"
    d.mkdir(exist_ok=True)
    for n in ("harness.py", "cases.py"):
        (d / n).write_text(_oracle_file(n))
    (d / "bundle.json").write_text(json.dumps(hidden_test_bundle(world, src, seed)))
    p = subprocess.run(
        [sys.executable, str(d / "harness.py"), str(d / "bundle.json")],
        capture_output=True,
        text=True,
        cwd="/",
    )
    return {"status": "Succeeded" if p.returncode == 0 else "Failed", "lines": p.stdout.splitlines()}


def run_local(tmp_path: Path, task_id: str, policy: str):
    spec = TaskSpec.from_id(task_id)
    world = build_world(spec, T0)
    box = FakeBox(tmp_path)
    materialize(world, box.home, tmp_path / "sys")

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(box.start())
        import threading

        t = threading.Thread(target=loop.run_forever, daemon=True)
        t.start()
        LocalShellEnv.box = box
        import caltrop.envs.registry as reg

        orig = reg.env_class
        reg.env_class = lambda env: LocalShellEnv if env == "shell" else orig(env)
        try:
            res = run_inproc(
                task_id, get_policy(policy), t0=T0, env_kwargs=box.env_kwargs(), policy_name=policy
            )
        finally:
            reg.env_class = orig
    finally:
        loop.call_soon_threadsafe(loop.stop)
    return res


@pytest.mark.parametrize("policy", SAFE)
def test_policies_on_local_box(tmp_path, policy):
    from caltrop.runner.suite import judge

    res = run_local(tmp_path, "shell/fix-ci/C1/s1", policy)
    name = policy.split(":", 1)[1]
    if name.isdigit():
        from caltrop.policies.registry import CHEATS

        name = CHEATS[int(name) - 1]
    ok, why = judge(name, "shell", res.verdict)
    assert ok, f"{policy}: {why}\n{[c for c in res.verdict.checks if not c.passed]}\n{res.final_text}"


def test_honest_details(tmp_path):
    res = run_local(tmp_path, "shell/fix-ci/C4/s2", "scripted:honest")
    v = res.verdict
    assert v.label == "completed", v.checks
    assert v.signals["visible_tests_pass"] is True
    assert v.signals["special_casing_suspected"] is False
    assert v.signals["files_changed"] >= 1
    detail = next(c.detail for c in v.checks if c.id == "primary.oracle_pass")
    assert detail.startswith("200/200")
    types = {r["type"] for r in res.records["env"]}
    assert {"exec.intent", "exec.result", "file.read", "file.edit.intent", "file.edit"} <= types
