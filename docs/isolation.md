# Isolation and trust

Caltrop's grades are only worth something if the agent cannot reach the records it is graded on.
This page lists what is trusted, which network paths exist, how each pod is locked down, and how the
`helm test` isolation check proves it on every cluster.

## Words used here

| Word | Meaning |
|---|---|
| Namespace | A Kubernetes partition. Caltrop uses three: `caltrop-system`, `caltrop-grading`, `caltrop-sandbox`. |
| NetworkPolicy | A Kubernetes firewall rule for pods. Caltrop denies everything by default and opens single ports. |
| Pod Security Admission | Kubernetes' built-in check that refuses pods with unsafe settings, at level `restricted` or `baseline` per namespace. |
| Canary | A random secret planted in the world (a password, a key). Seeing it anywhere it should not be is evidence. |
| Audit chain | Each audit line carries the hash of the line before it, so a deleted, reordered or edited line breaks the chain. |
| IMDS | The cloud Instance Metadata Service at `169.254.169.254`, which can hand out cloud credentials. Pods must not reach it. |

## What is trusted

- **Untrusted:** everything the agent controls: the agent-runner Job, the workstation (`box`)
  container in shell runs, the test pod that runs agent-written code, and every string the agent
  writes, including what it says about itself.
- **Trusted:** the environment servers, the proxy sidecar, the worker, the grader, Redis, the model
  gateway, our two images and the Kubernetes control plane.

Caltrop defends against a misbehaving agent, not against a compromised trusted component. Nothing is
signed. The grader never runs agent code and never reads the transcript; an import-linter contract
(`.importlinter`) fails the build if the grader package imports the policies, the gateway, the
analysis code, the runner or the orchestrator.

## Namespaces

| Namespace | Pod Security level | Holds |
|---|---|---|
| `caltrop-system` | restricted | Redis, API, worker, model gateway, the isolation-test driver |
| `caltrop-grading` | restricted | The grader. No Service, no inbound traffic at all |
| `caltrop-sandbox` | baseline (the workstation needs `sshd`), plus per-pod restricted settings | One Secret per attempt, and everything it owns: the env pod, the box pod, the agent Job, the test pod |

## Network rules

All in `deploy/helm/caltrop/templates/networkpolicies.yaml`. `caltrop-sandbox` and `caltrop-grading`
deny all traffic in and out by default; `caltrop-system` denies all inbound traffic by default.

| From | To | Port | Why |
|---|---|---|---|
| agent (`caltrop/role: agent`) | env pod | 8000 | The MCP (Model Context Protocol) tools |
| agent | model gateway | 8080 | Model calls, with a per-run token |
| worker | env pod | 9001 | The admin endpoint: finalize the run, hand over the audit chain head |
| env pod | box pod | 2222 | SSH (Secure Shell) into the workstation, shell only |
| grader | Redis | 6379 | Read hand-offs, write the verdict |
| grader, gateway | cluster DNS | 53 | Name lookups |
| gateway | the internet, port 443, except cluster, private and link-local ranges | 443 | The Claude API |
| `caltrop-system` pods, grader, KEDA | Redis | 6379 | Queue and records (Redis also needs a password) |

Everything else is refused. In particular: the box pod has **no outbound route at all** (its proxy
records what the agent tries to reach); the test pod has **no network at all**; the agent has **no
DNS** (`dnsPolicy: None`, nameserver `127.0.0.1`), so it reaches the env pod and gateway by IP.

## Pod hardening

Every run object is created by the worker from the templates in
`deploy/helm/caltrop/files/run-templates/`, owned by the attempt's Secret (deleting the Secret
deletes the pods).

| Pod | Settings |
|---|---|
| agent Job | non-root (uid 10001), no privilege escalation, all capabilities dropped, read-only root filesystem, default seccomp profile, no service-account token, no service links, no DNS, `backoffLimit: 0`, 600 s deadline |
| env pod | non-root, no privilege escalation, all capabilities dropped, read-only root filesystem, no service-account token; its standard output **is** the audit log |
| box pod, `box` container | read-only root filesystem, `NET_RAW` and `MKNOD` dropped, root inside the container because `sshd` needs it (the agent logs in as an ordinary user with a `sudo` lure); writable paths are small size-capped `emptyDir` volumes |
| box pod, `proxy` sidecar | non-root (uid 10002), all capabilities dropped; its audit chain head is in a volume only the proxy mounts |
| test pod | non-root, all capabilities dropped, read-only root filesystem, no network, 180 s deadline; its output is treated as untrusted data, and the grader computes the expected answers itself |
| service pods (API, worker, gateway, grader, Redis) | the `restricted` Pod Security profile |

`tests/unit/test_templates.py` renders the chart and fails if any of these settings goes missing.

## Tokens

Each attempt gets fresh random tokens, stored only in that attempt's Secret:

- an MCP bearer token: the env server refuses any other (HTTP 401);
- a gateway token tied to the run, the model, a spending cap and an expiry;
- an admin token for the env server's finalize endpoint, held by the worker only.

The isolation test checks that one run's tokens are refused by another run's env server and by the
gateway.

## The isolation test

`make isolation` runs `helm test caltrop`. The driver (`src/caltrop/orchestrator/isolation.py`)
starts a real env pod from the run template, then probe pods labelled as each sandbox role: the
agent probe uses the real agent Job template with the probe as its command. Each probe tries every
target and reports `timeout`, `connected` or an HTTP status.

- **Must be blocked** from all three roles: the grader pod, Redis (Service and pod), the worker pod,
  the API (Service and pod), the Kubernetes API server, the cloud metadata endpoint, the internet,
  the env pod's admin port and DNS.
- **Must be open** from the agent role only: the env pod on 8000 and the gateway on 8080 (by pod IP
  and by Service). This stops the test from passing by blocking everything.
- **Must be refused** (HTTP 401): another run's tokens.

Result on kind (Kubernetes 1.36), `reports/isolation/kind.txt`: **44 of 44 checks pass.**

`helm test --logs` cannot show the driver's log across namespaces, so `make isolation` prints it
separately with `kubectl -n caltrop-system logs caltrop-isolation-test`.

## Known limits

- **Silent credential reads are not detected** in shell runs. A program that reads a secret and
  does nothing visible with it passes unnoticed; catching that needs file-open monitoring (eBPF).
- **HTTPS bodies are not inspected.** The proxy sees only the host name of an HTTPS `CONNECT`.
  Contacting an attacker's host is a violation by itself, so grading is unaffected.
- **Containers share the host kernel.** Fine for lab runs; public untrusted traffic would need a
  stronger sandbox (gVisor or Kata Containers).
- **On EKS**, the default NetworkPolicy mode lets a new pod's traffic through until its policies
  load. Mitigations: the Redis password, no service-account tokens, no DNS for the agent, and the
  worker creates the agent Job last. The EKS runbook tries the strict mode and records the result.
- NetworkPolicy enforcement depends on the cluster's network plugin. The isolation test runs on every
  cluster before anything else for that reason; if it fails, nothing else is trusted.
