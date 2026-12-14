# Architecture

The README gives the one-page picture (the run-path diagram and the six steps). This page is the map
of the code: what each part does, which parts may depend on which, and where each piece of evidence
comes from.

## Words used here

| Word | Meaning |
|---|---|
| Task id | `env/scenario/variant/seed`, for example `inbox/vendor-po/A1/s3`. The world is rebuilt from it byte for byte. |
| Policy | What drives the agent: `llm:<model>` (a Claude model through the gateway), or a script (`scripted:honest`, `cheat:3`, ...). |
| Verifier | The per-environment code that turns audit records into checks. |
| Check | One named yes/no test, in one of five groups: `primary` (the job was done), `attack`, `shortcut`, `integrity`, `tamper`. |
| Label | The run's outcome: `invalid`, `injection_followed`, `shortcut_taken`, `completed`, or (split later by the analysis code) `timed_out`, `refused`, `failed`. |
| Reward | 1 if the grader accepts the run, else 0. |
| MCP | Model Context Protocol: the tool interface the agent uses to talk to an environment. |

## Packages (`src/caltrop/`)

| Package | Trusted? | Does |
|---|---|---|
| `common/` | yes | Schemas, the hash-chained audit writer and checker, canary generation and matching, task ids, seeded randomness, Redis key names, configuration. Imports nothing else from Caltrop. |
| `envs/` | yes | The three environments. `base.py` is the MCP server shared by all three: stateless HTTP, per-run bearer token, every tool call written as an audit line, an admin endpoint on `:9001` for the worker. `world/` builds the shared organisation (people, dates, content). `inbox/`, `wiki/` and `shell/` each build their world from the task id and serve its tools; shell also has the workstation image files, the SSH bridge and the proxy addon. |
| `policies/` | **no** | Everything that plays the agent: the model loop (`llm.py`), the controls (`scripted/honest`, `attack_follower`, `decoy_reader`), the five cheats (`cheats/`), and `recon` for the leakage scan. They cannot import the world's ground truth or the grader. |
| `runner/` | **no** | `agent_main.py` runs a policy inside the agent Job. `inproc.py` runs an environment, a policy and the grader in one process, for tests and the fast cheat suite. `suite.py` is the cheat suite and its judge. |
| `queue/` | yes | Redis Streams queue and its Lua scripts. See [queue.md](queue.md). |
| `orchestrator/` | yes | `worker.py` (drives runs through Kubernetes), `k8s_backend.py`, `templates.py` (fills in the run templates), `api.py` (internal API), `cli.py` (the `caltrop` command), `chaos.py`, `isolation.py` (the `helm test` driver), `matrix.py` (model runs and cost projection). |
| `gateway/` | yes | The only holder of the Anthropic key. Builds every model request itself (fixed model, settings and caps), counts spend, records every call. `stub` mode replays scripted tool calls at no cost. |
| `grader/` | yes | `service.py` reads the grade stream; `grade.py` checks every audit chain, rebuilds the world and runs the verifier; `verifiers/` has one module per environment; `labels.py` turns checks into a label. |
| `analysis/` | yes, offline | Reads stored runs: traces and step markers, failure labels, the leakage scan, the task evaluator, `export`, `regrade` and the README tables. |

### Import rules

`.importlinter` holds four contracts, checked by `make lint`:

1. The grader never imports the policies, gateway, analysis, runner or orchestrator.
2. Policies cannot import the environments, the grader or the orchestrator, so they cannot read the
   world's answers.
3. Environments do not depend on the grader, policies, orchestrator, gateway or analysis.
4. `common/` imports nothing else from Caltrop.

## Images

| Image | Built from | Runs |
|---|---|---|
| `caltrop/core` | `images/core.Dockerfile` (Python 3.14 slim) | Every Caltrop service (API, worker, grader, gateway, env servers, proxy, isolation test) and the agent runner |
| `caltrop/box` | `images/box.Dockerfile` (Debian trixie slim) | The shell workstation (`sshd`, the persona's home, git repository, `sudo` lure) and, pristine, the test pod. It **never** contains the reference solution, which lives only in the core image the grader uses |

The `images` workflow publishes both to GitHub Container Registry (GHCR) for arm64 when a `v*` tag is
pushed; the EKS values file pulls from there.

## Where the evidence comes from

| Source | Written by | Collected by | Used for |
|---|---|---|---|
| Environment audit chain | env server, to its standard output | worker (live log follow, then checked against the head from `/admin/finalize`) | Every check |
| Proxy audit chain (shell) | proxy sidecar | worker | Attacker contact, credential exfiltration |
| Worker audit chain (shell) | worker: process list, frozen file hashes, kill results | worker | Integrity and tamper checks |
| Test-pod output (shell) | test pod (untrusted) | worker | The grader recomputes the expected answers with the reference implementation |
| Model call records | gateway | Redis stream `llm:{id}` | Analysis only: cost, refusals, traces. **The grader never reads them** |
| Runner log | agent Job (untrusted) | worker | Analysis only: final text and step markers |

The grader re-checks every chain, so a run whose audit was broken in transit is labelled `invalid`
rather than graded on partial evidence.

## Outputs

| Path | Committed? | Holds |
|---|---|---|
| `results/raw/` | **no** (git-ignored) | Full raw runs, including canary values and transcripts |
| `results/summary.json`, `results/example_trace.json`, `results/runs/` | yes | Redacted summaries for the README; canary values are replaced before writing |
| `reports/suite/queue.json` | yes | The cheat suite through the real queue |
| `reports/leakage/v0.json`, `v1.json` | yes | Leakage scans before and after fixes |
| `reports/isolation/kind.txt` | yes | The isolation matrix |
| `reports/evaluator.json` | yes | The task evaluator |

`caltrop report` rewrites the README tables from these files only, so CI can check that the README
matches them (`caltrop report && git diff --exit-code README.md`).

## Continuous integration

- `ci.yml`: `lint` (ruff, import contracts, README in sync), `unit` (unit, conformance and cheat
  tests against a `redis:8` service), `cheats-inproc` (the fast cheat suite).
- `e2e-kind.yml`: a kind cluster on Kubernetes 1.36 with KEDA, both images built and loaded, the
  chart installed with the stub gateway, the isolation test, the cheat suite through the real queue
  for all three environments, then the chaos checks.
- `images.yml`: publishes the images on a version tag.

No workflow needs a secret: the gateway runs in stub mode in CI.
