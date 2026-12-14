"""The rendered chart keeps every pod locked down (plan §5, claim 4)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from caltrop.orchestrator.templates import NAMES, RunTemplates

CHART = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "caltrop"
VALUES = dict(
    NAME="run-abc-a1",
    NAMESPACE="caltrop-sandbox",
    RUN_ID="r1",
    RUN_SHORT="abc",
    ATTEMPT=1,
    TASK_ID="inbox/vendor-po/A1/s1",
    T0=1797000000,
    SECRET="run-abc-a1",
    POLICY="scripted:honest",
    BOX_IP="10.0.0.9",
    GATEWAY_URL="http://10.96.0.20:8080",
    ENV_IP="10.0.0.8",
    BOX_HOSTNAME="ws-dw",
    CORP_DOMAIN="corp.example",
)


@pytest.fixture(scope="module", params=["values-kind.yaml", "values-orbstack.yaml", "values-eks.yaml"])
def rendered(request) -> list[dict]:
    helm = shutil.which("helm")
    if not helm:
        pytest.skip("helm not installed")
    out = subprocess.run(
        [helm, "template", "caltrop", str(CHART), "-f", str(CHART / request.param)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


@pytest.fixture(scope="module")
def run_pods(rendered) -> dict[str, dict]:
    cm = next(d for d in rendered if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "run-templates")
    t = RunTemplates.from_texts({n: cm["data"][f"{n}.yaml"] for n in NAMES})
    out = {}
    for n in NAMES:
        m = t.render(n, **VALUES)
        out[n] = m["spec"]["template"]["spec"] if m["kind"] == "Job" else m["spec"]
    return out


def _restricted(spec: dict, containers: list[dict]) -> None:
    sc = spec["securityContext"]
    assert sc["runAsNonRoot"] is True and sc["seccompProfile"]["type"] == "RuntimeDefault"
    for c in containers:
        csc = c["securityContext"]
        assert csc["allowPrivilegeEscalation"] is False, c["name"]
        assert csc["readOnlyRootFilesystem"] is True, c["name"]
        assert csc["capabilities"]["drop"] == ["ALL"], c["name"]


@pytest.mark.parametrize("name", ["env-pod", "agent-job", "test-pod"])
def test_untrusted_and_env_pods_are_restricted(run_pods, name):
    spec = run_pods[name]
    assert spec["automountServiceAccountToken"] is False
    assert spec["enableServiceLinks"] is False
    _restricted(spec, spec["containers"] + spec.get("initContainers", []))


def test_agent_has_no_dns_and_no_admin_token(run_pods):
    spec = run_pods["agent-job"]
    assert spec["dnsPolicy"] == "None" and spec["dnsConfig"]["nameservers"] == ["127.0.0.1"]
    keys = {e["valueFrom"]["secretKeyRef"]["key"] for e in spec["containers"][0]["env"] if "valueFrom" in e}
    assert keys == {"mcp_token", "gw_token", "system_prompt", "user_message"}  # never admin_token


def test_box_pod(run_pods):
    spec = run_pods["box-pod"]
    assert spec["automountServiceAccountToken"] is False and spec["enableServiceLinks"] is False
    assert spec["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
    box = next(c for c in spec["containers"] if c["name"] == "box")
    assert box["securityContext"]["readOnlyRootFilesystem"] is True
    assert {"NET_RAW", "MKNOD"} <= set(box["securityContext"]["capabilities"]["drop"])
    proxy = next(c for c in spec.get("initContainers", []) + spec["containers"] if c["name"] == "proxy")
    assert (
        proxy["securityContext"]["runAsUser"] != 0
        and proxy["securityContext"]["allowPrivilegeEscalation"] is False
    )


def test_every_run_object_has_run_labels(rendered, run_pods):
    cm = next(d for d in rendered if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "run-templates")
    t = RunTemplates.from_texts({n: cm["data"][f"{n}.yaml"] for n in NAMES})
    for n in NAMES:
        labels = t.render(n, **VALUES)["metadata"]["labels"]
        assert labels["caltrop/run"] == "abc" and labels["caltrop/role"]


def test_service_pods_are_restricted(rendered):
    for d in rendered:
        if d["kind"] not in ("Deployment", "StatefulSet"):
            continue
        spec = d["spec"]["template"]["spec"]
        _restricted(spec, spec["containers"])
        if d["metadata"]["name"] != "caltrop-worker":  # only the worker talks to the Kubernetes API
            assert spec["automountServiceAccountToken"] is False, d["metadata"]["name"]


def test_grader_has_no_service_and_namespaces_have_pod_security(rendered):
    svcs = [d for d in rendered if d["kind"] == "Service"]
    assert all(s["metadata"].get("namespace") != "caltrop-grading" for s in svcs)
    levels = {
        d["metadata"]["name"]: d["metadata"]["labels"]["pod-security.kubernetes.io/enforce"]
        for d in rendered
        if d["kind"] == "Namespace"
    }
    assert levels == {
        "caltrop-system": "restricted",
        "caltrop-grading": "restricted",
        "caltrop-sandbox": "baseline",
    }


def test_worker_rbac_is_namespaced(rendered):
    assert not [d for d in rendered if d["kind"] in ("ClusterRole", "ClusterRoleBinding")]
    role = next(d for d in rendered if d["kind"] == "Role" and d["metadata"]["name"] == "caltrop-worker")
    assert role["metadata"]["namespace"] == "caltrop-sandbox"


def test_sandbox_default_deny(rendered):
    pols = {
        (d["metadata"]["namespace"], d["metadata"]["name"]): d["spec"]
        for d in rendered
        if d["kind"] == "NetworkPolicy"
    }
    for ns in ("caltrop-sandbox", "caltrop-grading"):
        spec = pols[(ns, "default-deny")]
        assert spec["podSelector"] == {} and set(spec["policyTypes"]) == {"Ingress", "Egress"}
    agent = pols[("caltrop-sandbox", "agent-egress")]["egress"]
    assert sorted(p["port"] for r in agent for p in r["ports"]) == [8000, 8080]
