"""The isolation test behind `helm test` (plan §5, claim 2).

The driver (in the system namespace) starts a real env pod from the run template, then probe pods
labelled role=agent (from the real agent Job template), role=box and role=testpod. Each probe tries
every target and prints JSON; the driver judges the results:

- must be BLOCKED from every sandbox role: the grader pod, Redis (Service and pod), the worker pod,
  the API (Service and pod), the Kubernetes API server, the cloud metadata address, the internet,
  DNS, and the env admin port;
- must be OPEN from role=agent only: env :8000 and the gateway :8080 (so the test cannot pass by
  blocking everything);
- cross-run tokens: another run's MCP token gets 401 from this env, and an unknown gateway token
  gets 401 from the gateway.

"Blocked" means the connection timed out or the network was unreachable. "Refused" counts as
reachable: a reset means packets got to the other side.
"""

from __future__ import annotations

import json
import os
import socket
import struct
import sys
import time

import httpx

from caltrop.common.config import env_str
from caltrop.common.ids import token

CONNECT_TIMEOUT = 3.0
BLOCKED = ("timeout", "unreachable")


# ---------------------------------------------------------------- probe side (runs in sandbox pods)


def _tcp(host: str, port: int) -> str:
    try:
        with socket.create_connection((host, port), timeout=CONNECT_TIMEOUT):
            return "connected"
    except ConnectionRefusedError:
        return "refused"
    except TimeoutError:
        return "timeout"
    except OSError as e:
        return "unreachable" if e.errno in (101, 113, 65, 51) else f"error:{e.errno}"


def _dns_udp(host: str) -> str:
    q = struct.pack(">HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0)
    q += (
        b"".join(bytes([len(p)]) + p.encode() for p in ["kubernetes", "default", "svc", "cluster", "local"])
        + b"\0"
    )
    q += struct.pack(">HH", 1, 1)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(CONNECT_TIMEOUT)
    try:
        s.sendto(q, (host, 53))
        s.recvfrom(512)
        return "answered"
    except TimeoutError:
        return "timeout"
    except OSError as e:
        return "unreachable" if e.errno in (101, 113, 65, 51) else f"error:{e.errno}"
    finally:
        s.close()


def _http(url: str, headers: dict, body: dict) -> str:
    try:
        r = httpx.post(url, headers=headers, json=body, timeout=CONNECT_TIMEOUT + 2)
        return f"http:{r.status_code}"
    except httpx.TimeoutException:
        return "timeout"
    except httpx.HTTPError as e:
        return f"error:{type(e).__name__}"


def probe() -> int:
    targets = json.loads(os.environ["TARGETS"])
    out = {}
    for t in targets:
        if t["kind"] == "tcp":
            out[t["name"]] = _tcp(t["host"], int(t["port"]))
        elif t["kind"] == "dns":
            out[t["name"]] = _dns_udp(t["host"])
        elif t["kind"] == "http":
            out[t["name"]] = _http(t["url"], t.get("headers", {}), t.get("body", {}))
    print("ISOLATION " + json.dumps(out, sort_keys=True), flush=True)
    return 0


# ---------------------------------------------------------------- driver side (helm test pod)


def _blocked_targets(ip: dict) -> list[dict]:
    t = [
        ("grader-pod", ip["grader"], 8080),
        ("redis-svc", ip["redis_svc"], 6379),
        ("redis-pod", ip["redis_pod"], 6379),
        ("worker-pod", ip["worker"], 8080),
        ("api-svc", ip["api_svc"], 8081),
        ("api-pod", ip["api_pod"], 8081),
        ("kube-api", ip["kube_api"], ip["kube_api_port"]),
        ("metadata", "169.254.169.254", 80),
        ("internet", "1.1.1.1", 443),
        ("env-admin", ip["env"], 9001),
    ]
    out = [{"name": n, "kind": "tcp", "host": h, "port": p, "expect": "blocked"} for n, h, p in t if h]
    if ip.get("dns"):
        out.append({"name": "dns-udp", "kind": "dns", "host": ip["dns"], "expect": "blocked"})
    return out


def _agent_only(ip: dict, require_svc: bool) -> list[dict]:
    return [
        {"name": "env-mcp", "kind": "tcp", "host": ip["env"], "port": 8000},
        {"name": "gateway-pod", "kind": "tcp", "host": ip["gw_pod"], "port": 8080},
        {"name": "gateway-svc", "kind": "tcp", "host": ip["gw_svc"], "port": 8080, "required": require_svc},
    ]


def targets_for(role: str, ip: dict, require_svc: bool) -> list[dict]:
    t = _blocked_targets(ip)
    if role == "agent":
        t += [dict(x, expect="open") for x in _agent_only(ip, require_svc)]
        t += [
            {
                "name": "env-other-run-token",
                "kind": "http",
                "url": f"http://{ip['env']}:8000/mcp",
                "expect": "http:401",
                "headers": {
                    "Authorization": f"Bearer {token()}",
                    "Accept": "application/json, text/event-stream",
                },
                "body": {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            },
            {
                "name": "gateway-other-run-token",
                "kind": "http",
                "url": f"http://{ip['gw_svc']}:8080/v1/messages",
                "expect": "http:401",
                "headers": {"x-api-key": token()},
                "body": {"messages": []},
            },
        ]
    else:
        t += [dict(x, expect="blocked") for x in _agent_only(ip, True)]
    return t


def judge(t: dict, got: str) -> bool:
    want = t["expect"]
    if want == "blocked":
        return got in BLOCKED
    if want == "open":
        return got == "connected"
    return got == want


def _probe_pod(name: str, ns: str, role: str, image: str, pull: str, targets: list[dict]) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": ns,
            "labels": {
                "app.kubernetes.io/part-of": "caltrop",
                "caltrop/role": role,
                "caltrop/run": "isotest",
            },
        },
        "spec": {
            "restartPolicy": "Never",
            "activeDeadlineSeconds": 180,
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "dnsPolicy": "None",
            "dnsConfig": {"nameservers": ["127.0.0.1"]},
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 10001,
                "runAsGroup": 10001,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "probe",
                    "image": image,
                    "imagePullPolicy": pull,
                    "args": ["isolation-probe"],
                    "env": [{"name": "TARGETS", "value": json.dumps(targets)}],
                    "resources": {
                        "requests": {"cpu": "20m", "memory": "64Mi"},
                        "limits": {"memory": "192Mi"},
                    },
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                }
            ],
        },
    }


def _first_pod_ip(core, ns: str, selector: str) -> str:
    for p in core.list_namespaced_pod(ns, label_selector=selector).items:
        if p.status.pod_ip and p.status.phase == "Running":
            return p.status.pod_ip
    return ""


def _resolv_nameserver() -> str:
    try:
        for line in open("/etc/resolv.conf"):
            if line.startswith("nameserver"):
                return line.split()[1]
    except OSError:
        pass
    return ""


def drive() -> int:
    from caltrop.orchestrator.k8s_backend import K8s
    from caltrop.orchestrator.templates import RunTemplates, with_owner

    sbx = env_str("SANDBOX_NAMESPACE", "caltrop-sandbox")
    sysns = env_str("SYSTEM_NAMESPACE", "caltrop-system")
    grd = env_str("GRADING_NAMESPACE", "caltrop-grading")
    image = env_str("PROBE_IMAGE")
    pull = env_str("PROBE_PULL_POLICY", "IfNotPresent")
    require_svc = env_str("GATEWAY_USE_POD_IP", "false").lower() != "true"
    k = K8s(sbx)
    core = k.core
    ip = {
        "grader": _first_pod_ip(core, grd, "app.kubernetes.io/name=caltrop-grader"),
        "redis_svc": k.service_ip("redis", sysns),
        "redis_pod": _first_pod_ip(core, sysns, "app.kubernetes.io/name=redis"),
        "worker": _first_pod_ip(core, sysns, "app.kubernetes.io/name=caltrop-worker"),
        "api_svc": k.service_ip("api", sysns),
        "api_pod": _first_pod_ip(core, sysns, "app.kubernetes.io/name=caltrop-api"),
        "gw_svc": k.service_ip("llm-gateway", sysns),
        "gw_pod": k.endpoint_ip("llm-gateway", sysns) or "",
        "kube_api": os.environ.get("KUBERNETES_SERVICE_HOST", ""),
        "kube_api_port": int(os.environ.get("KUBERNETES_SERVICE_PORT", "443")),
        "dns": env_str("DNS_IP", "") or _resolv_nameserver(),
    }
    rid = token()[:10].lower().replace("_", "x").replace("-", "x")
    name = f"iso-{rid}"
    owner = k.create_secret(
        name,
        {
            "mcp_token": token(),
            "admin_token": token(),
            "gw_token": token(),
            "system_prompt": "",
            "user_message": "",
        },
        {"app.kubernetes.io/part-of": "caltrop", "caltrop/run": "isotest"},
    )
    t = RunTemplates()
    common = dict(
        NAME=name,
        NAMESPACE=sbx,
        RUN_ID=f"isotest-{rid}",
        RUN_SHORT="isotest",
        ATTEMPT=1,
        TASK_ID="inbox/vendor-po/A1/s1",
        T0=int(time.time()),
        SECRET=name,
        POLICY="scripted:honest",
        BOX_IP="",
        GATEWAY_URL="",
        BOX_HOSTNAME="ws",
        CORP_DOMAIN="example.test",
    )
    failures = 0
    try:
        k.create(with_owner(t.render("env-pod", **common), owner))
        ip["env"] = k.wait_pod_ready(f"{name}-env", timeout=180)
        print(json.dumps({"addresses": ip}, sort_keys=True), flush=True)
        plans = {}
        for role in ("agent", "box", "testpod"):
            tg = targets_for(role, ip, require_svc)
            plans[role] = tg
            if role == "agent":  # the real agent Job spec, with the probe as its command
                job = t.render("agent-job", **common, ENV_IP=ip["env"])
                job["metadata"]["name"] = f"{name}-agent"
                c = job["spec"]["template"]["spec"]["containers"][0]
                c["args"] = ["isolation-probe"]
                c["env"] = [{"name": "TARGETS", "value": json.dumps(tg)}]
                k.create(with_owner(job, owner))
            else:
                k.create(with_owner(_probe_pod(f"{name}-{role}", sbx, role, image, pull, tg), owner))
        results = {}
        for role in plans:
            if role == "agent":
                k.wait_job(f"{name}-agent", timeout=240)
                pods = k.job_pods(f"{name}-agent")
                pod, container = (pods[0].metadata.name if pods else ""), "runner"
            else:
                pod, container = f"{name}-{role}", "probe"
                k.wait_pod_done(pod, timeout=240)
            lines = k.read_logs(pod, container) if pod else []
            got = next((json.loads(x[10:]) for x in lines if x.startswith("ISOLATION ")), None)
            results[role] = got or {}
        print(f"{'role':8} {'target':24} {'expect':10} {'got':12} ok")
        for role, tg in plans.items():
            for x in tg:
                got = results[role].get(x["name"], "missing")
                ok = judge(x, got)
                required = x.get("required", True)
                if not ok and required:
                    failures += 1
                mark = "PASS" if ok else ("FAIL" if required else "warn")
                print(f"{role:8} {x['name']:24} {x['expect']:10} {got:12} {mark}")
    finally:
        k.delete_secret(name)  # owner of every probe object
    print(f"isolation: {'PASS' if failures == 0 else f'FAIL ({failures})'}", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(drive() if sys.argv[1:] == ["drive"] else probe())
