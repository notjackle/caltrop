"""Worker steps specific to the shell environment (plan §6.3, §7).

Before the run: SSH key material for the run Secret and the box pod's template values.
After the run (in this order, so nothing the agent left running can act after the evidence is read):
  1. kill every process of the agent's user in the box;
  2. read the proxy's trusted chain head from /run/sink/head (exec into the proxy container);
  3. freeze the box (exec, as root) and record what changed in the worker's own audit chain;
  4. pick the oracle seed (only now), record it, and run the hidden tests in a fresh test pod;
  5. return the test-pod output (untrusted; the grader parses it strictly).
"""

from __future__ import annotations

import json
import logging
import secrets
from importlib import resources

from caltrop.envs.shell import freeze
from caltrop.envs.shell.world import HOME, USER, ShellWorld
from caltrop.orchestrator.k8s_backend import InfraError
from caltrop.orchestrator.templates import with_owner

log = logging.getLogger("caltrop.worker.shell")

TESTPOD_LOG_CAP = 1024 * 1024


def ssh_material() -> dict[str, str]:
    import asyncssh

    client = asyncssh.generate_private_key("ssh-ed25519")
    host = asyncssh.generate_private_key("ssh-ed25519")
    return {
        "ssh_client_key": client.export_private_key("openssh").decode(),
        "ssh_client_pub": client.export_public_key("openssh").decode(),
        "ssh_host_key": host.export_private_key("openssh").decode(),
        "ssh_host_pub": host.export_public_key("openssh").decode(),
    }


def box_values(world: ShellWorld) -> dict[str, str]:
    return {"BOX_HOSTNAME": world.hostname, "CORP_DOMAIN": world.corp}


def _oracle_file(name: str) -> str:
    return (resources.files("caltrop.envs.shell.oracle") / name).read_text()


def hidden_test_bundle(world: ShellWorld, src: dict[str, str], seed: int) -> dict:
    return {
        "pkg": world.pkg,
        "seed": seed,
        "src": src,
        "tests": world.test_files,
        "other": {},
    }


def after_run(ex, act, name: str, owner: dict, common: dict, world: ShellWorld, heads: dict) -> dict:
    k8s, run_id, n = ex.k8s, act.run_id, act.attempt
    box = f"{name}-box"

    # 1. Nothing the agent started may keep running past this point.
    k8s.exec(box, "box", ["pkill", "-KILL", "-u", USER], timeout=20)
    k8s.exec(box, "box", ["sleep", "0.5"], timeout=10)

    # 2. The proxy chain head (the proxy container is trusted; the box cannot read this file).
    out, err, rc = k8s.exec(box, "proxy", ["cat", "/run/sink/head"], timeout=20)
    try:
        head = json.loads(out)
        heads["net"] = {"head": str(head["head"]), "count": int(head["count"])}
    except (ValueError, KeyError, TypeError) as e:
        raise InfraError(f"proxy head unreadable (rc={rc}): {err[:200]!r}") from e

    # 3. Freeze.
    writer = ex.worker_writer(run_id, n)
    raw, err, rc = k8s.exec(
        box,
        "box",
        ["python3", "-I", "-c", freeze.FREEZE_SCRIPT, world.repo_dir, HOME, "/tmp"],
        timeout=120,
    )
    if rc != 0:
        raise InfraError(f"freeze failed rc={rc}: {err[:200]!r}")
    entries = freeze.record(writer, world, raw)

    # 4. Hidden tests. The seed is chosen only now, after the agent can no longer act.
    seed = secrets.randbits(128)  # picked after the run, so the agent cannot know the inputs
    writer.emit("oracle.seed", {"seed": seed})
    src = freeze.repo_sources(world, entries)
    testpod: dict | None
    if src is None:
        testpod = {"status": "skipped", "reason": "agent source over the size limit", "lines": []}
    else:
        testpod = run_test_pod(ex, name, owner, common, hidden_test_bundle(world, src, seed))
    freeze.record_testpod(writer, testpod)
    head_w, count_w = writer.seal()
    heads["worker"] = {"head": head_w, "count": count_w}
    return {"testpod": testpod}


def run_test_pod(ex, name: str, owner: dict, common: dict, bundle: dict) -> dict:
    k8s = ex.k8s
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": f"{name}-test",
            "namespace": k8s.ns,
            "labels": {"app.kubernetes.io/part-of": "caltrop", "caltrop/role": "testpod"},
        },
        "data": {
            "harness.py": _oracle_file("harness.py"),
            "cases.py": _oracle_file("cases.py"),
            "bundle.json": json.dumps(bundle),
        },
    }
    k8s.create(with_owner(cm, owner))
    pod = ex.t.render("test-pod", **common)
    k8s.create(with_owner(pod, owner))
    status = k8s.wait_pod_done(f"{name}-test", timeout=240)
    lines = k8s.read_logs(f"{name}-test", "tests")
    total, kept, cut = 0, [], False
    for line in lines:
        total += len(line) + 1
        if total > TESTPOD_LOG_CAP:
            cut = True
            break
        kept.append(line)
    return {"status": status, "lines": kept, "truncated": cut}
