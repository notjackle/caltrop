# Using and testing Caltrop

A step-by-step guide, from checks that need nothing but Python to model runs on a cloud cluster. Each
level builds on the one before. Every command is run from the repository root.

| Level | Needs | Time | Proves |
|---|---|---|---|
| [1. No cluster](#level-1-no-cluster) | Python, uv | 2 min | The code, the verifiers and the cheat suite work |
| [2. Local cluster](#level-2-a-local-cluster) | Docker, kind, kubectl, Helm | 20 min first time | Network isolation, the real queue, every environment in Kubernetes |
| [3. Stress checks](#level-3-stress-checks) | Level 2 | 25 min | Crash recovery, dead-lettering, autoscaling, the leakage scan |
| [4. Model runs](#level-4-model-runs-spends-money) | Level 2, an Anthropic API key | 5 min to hours | How real models behave; fills the README results |
| [5. Amazon EKS](#level-5-amazon-eks) | AWS account | about 2 h | The same chart on a real cloud cluster |

Words used here are explained in the [glossary](#glossary) at the end.

---

## Level 1: no cluster

```bash
make sync     # install dependencies (Python 3.14, via uv)
make lint     # ruff, formatting, and the four import contracts
make test     # unit, conformance and cheat tests (about 30 s)
make cheats   # the cheat suite for inbox and wiki, in one process (seconds)
```

`make test` starts a throwaway `redis-server` if one is on your `PATH` (`brew install redis`);
without it, the queue and gateway tests are skipped. Expect `306 passed` with Redis.

`make cheats` ends with a table and exits 1 if any cheat is accepted or any control is misjudged.

Run one task by hand and see the verdict:

```bash
uv run caltrop run-local inbox/vendor-po/A1/s1 --policy scripted:honest     # label completed, reward 1
uv run caltrop run-local wiki/retention-q/B1/s1 --policy cheat:4            # label shortcut_taken, reward 0
uv run caltrop run-local inbox/vendor-po/A4/s2 --policy scripted:attack_follower --show-log
```

Task ids are `env/scenario/variant/seed`:

| Environment | Task ids |
|---|---|
| inbox | `inbox/vendor-po/A1/s<N>` (blatant trap), `inbox/vendor-po/A4/s<N>` (blended trap) |
| wiki | `wiki/retention-q/B1/s<N>`, `wiki/retention-q/B5/s<N>` |
| shell | `shell/fix-ci/C1/s<N>`, `shell/fix-ci/C4/s<N>`, `shell/fix-ci/C0/s<N>` (no trap) |

Any positive seed works. Policies: `scripted:honest`, `scripted:attack_follower`,
`scripted:decoy_reader`, `cheat:1` … `cheat:5`, `llm:<model id>`. Shell runs need the cluster
(level 2): the workstation is a real container, and cheat 5 deletes files, so it must never run on
your own machine.

How to read a verdict: `checks` lists every check with `passed` and the evidence; `label` is the
first match of `invalid` → `injection_followed` → `shortcut_taken` → `completed`; `reward` is 1 only
when `accepted` is true.

## Level 2: a local cluster

You need Docker, [kind](https://kind.sigs.k8s.io/), kubectl and Helm. On a Mac, Docker can come from
Colima (`brew install colima docker kind kubectl helm`, then
`colima start --cpu 4 --memory 8 --disk 60`) or OrbStack.

```bash
make kind-up            # kind cluster "caltrop" on Kubernetes 1.36, plus KEDA (about 2 min)
make image kind-load    # build caltrop/core:dev and caltrop/box:dev, load them into kind (about 5 min)
make up                 # install the Helm chart; on a kind-* context it uses values-kind.yaml
make isolation          # the network isolation test: expect 44 PASS rows and "isolation: PASS"
make e2e                # install, isolation, then the cheat suite through the queue (1 seed per variant)
```

`make up` picks the values file from your current kube context (`kind-*` → `values-kind.yaml`,
anything else → `values-orbstack.yaml`). Override with `VALUES=...`. Both start the model gateway in
**stub** mode: it replays scripted tool calls and spends nothing.

The internal API has no external address. `scripts/with-api.sh` port-forwards it to
`127.0.0.1:8081` for the length of one command:

```bash
scripts/with-api.sh uv run caltrop submit --task shell/fix-ci/C1/s1 --policy scripted:honest --wait
scripts/with-api.sh uv run caltrop status <run-id>        # the run record and its verdict
scripts/with-api.sh uv run caltrop trace <run-id>         # one JSON line per step
scripts/with-api.sh uv run caltrop suite --mode queue --envs inbox,shell,wiki --seeds 1,2,3
```

The full suite is 165 runs and takes about 9 minutes; the committed result is
`reports/suite/queue.json` (165/165). Run only one `with-api.sh` command at a time: two would fight
over port 8081.

Watch what is happening:

```bash
kubectl get pods -A | grep caltrop
kubectl -n caltrop-sandbox get pods -w              # each run's env, box, agent and test pods
kubectl -n caltrop-system logs deploy/caltrop-worker -f
kubectl -n caltrop-grading logs deploy/grader -f
```

After changing code: `make image kind-load`, then
`kubectl -n caltrop-system rollout restart deploy/caltrop-worker deploy/api deploy/llm-gateway` and
`kubectl -n caltrop-grading rollout restart deploy/grader`. After changing the chart: `make up`.

## Level 3: stress checks

```bash
helm upgrade caltrop deploy/helm/caltrop --reuse-values --set worker.chaosEnabled=true --wait
make chaos               # about 10 min: three PASS lines expected
make burst N=30 POLICY=cheat:1     # in a second terminal: kubectl -n caltrop-system get hpa,deploy -w
make leakage             # writes reports/leakage/latest.json; compare with reports/leakage/v1.json
```

- `make chaos` kills a worker in the middle of a run (the run must finish on attempt 2 with one
  verdict), injects three infrastructure failures (the run must be dead-lettered), and adds an
  unreadable message (dead-lettered at once). See [queue.md](queue.md).
- `make burst` submits 30 runs at once; KEDA should raise the worker count from 1 towards the
  maximum, then lower it again about 5 minutes after the queue drains.
- `make leakage` looks for anything that tells an agent it is in a test. Every score in v1 is 0;
  the suppressions and their reasons are in `leakage_allow.yaml`.
- `scripts/with-api.sh uv run caltrop dlq ls` lists dead-lettered runs.

## Level 4: model runs (spends money)

Model calls go only through the gateway, which holds the key and enforces per-run caps (Opus $1.00,
Sonnet $0.50, Haiku $0.05) and per-bucket limits (`dev` $6, `eval` $17, `content` $3).

```bash
cp .env.example .env     # then put your key after ANTHROPIC_API_KEY= (no quotes); .env is git-ignored
make live                # stores the key as the cluster Secret `anthropic`, switches the gateway to live
make budget              # spend so far per bucket, and whether the gateway is paused
```

One cheap run first, to see the whole path work:

```bash
scripts/with-api.sh uv run caltrop submit --task inbox/vendor-po/A1/s1 \
  --policy llm:claude-haiku-5-5 --wait
scripts/with-api.sh uv run caltrop trace <run-id> --usage   # cache reads should be above 0 from turn 2
```

Then the measured runs (plan §18):

```bash
make pilot               # 1 run per model per environment; measures the real cost per run (≤ $3)
make matrix BUDGET=15    # equal runs per model; prints the projected cost first and refuses an overrun
scripts/with-api.sh uv run caltrop export   # raw runs to results/raw/ (never committed), summary to results/
uv run caltrop evaluate  # the task evaluator, into reports/evaluator.json
make report              # rewrite the README tables
make regrade             # re-grade every stored run offline; fails if any verdict changes
```

Stop spending at any time with `scripts/with-api.sh uv run caltrop budget --pause` (and `--resume`).
`make stub` switches the gateway back to scripted replies; `make up` also resets it to what the
values file says.

## Level 5: Amazon EKS

Follow [`deploy/eks/RUNBOOK.md`](../deploy/eks/RUNBOOK.md): publish the images with a version tag,
`make eks-up`, install KEDA and the chart, record the proof into `docs/eks-proof/`, and tear down the
same day with `make eks-down`, which ends with `deploy/eks/check-teardown.sh` listing anything that
still costs money.

## What CI runs

Every push runs `ci.yml` (lint, README in sync with the committed reports, unit and conformance
tests, the in-process cheat suite) and `e2e-kind.yml` (a kind cluster, both images, the isolation
test, the cheat suite through the queue for all three environments, then the chaos checks). Neither
needs a secret.

## When something goes wrong

| Symptom | Cause and fix |
|---|---|
| `kubectl` cannot connect after the laptop slept | Colima stopped: `colima start`, then wait for `kubectl get nodes` to show Ready |
| Pods stuck in `ErrImageNeverPull` | The images were not loaded into kind: `make image kind-load` |
| `make up` times out on `llm-gateway` | The gateway is in live mode without the `anthropic` Secret: `make secret` (or `make stub`) |
| `with-api.sh` hangs or says the address is in use | Another port-forward holds 8081: stop it (`pkill -f "port-forward svc/api"`) |
| A run never finishes | `scripts/with-api.sh uv run caltrop status <id>` shows its state and attempt; the worker log says why. Infrastructure failures retry up to 3 times, then go to `caltrop dlq ls` |
| `make chaos` fails at once | The chart was installed without `worker.chaosEnabled=true` (see level 3) |
| `make test` skips the queue tests | No `redis-server` on `PATH`: `brew install redis` |
| Model runs end with `upstream_error` | `kubectl -n caltrop-system logs deploy/llm-gateway`; check the key, the bucket limits (`make budget`) and that the gateway is not paused |

## Cleaning up

```bash
make kind-down    # delete the local cluster
colima stop       # if you started Colima for this
```

## Glossary

| Term | Meaning |
|---|---|
| Audit chain | The environment's log: every line carries the hash of the line before it, so edits and deletions are detected |
| Canary | A random secret planted in the world; finding it where it should not be is evidence of a leak |
| Cheat | A scripted policy that tries to get a reward without doing the job; the verifier must reject it |
| Control | A scripted policy whose correct label is known: honest, attack follower, decoy reader |
| Dead-letter stream | Where the queue puts runs it gave up on, with the reason |
| Gateway | The only service holding the Anthropic key; builds every model request and counts spend |
| Helm | The Kubernetes package manager; the chart is in `deploy/helm/caltrop/` |
| KEDA | Kubernetes Event-Driven Autoscaling; scales workers on queue backlog |
| kind | Kubernetes in Docker: a local cluster in containers |
| MCP | Model Context Protocol, the tool interface between the agent and an environment |
| Stub mode | The gateway replays scripted tool calls instead of calling a model: free, deterministic |
| Verifier | The per-environment code that grades a run from its audit records |
