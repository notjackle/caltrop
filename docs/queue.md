# The run queue

How a submitted run gets to exactly one verdict, even when workers crash, Kubernetes misbehaves or a
message is garbage. The code is `src/caltrop/queue/streams.py` plus eight Lua scripts in
`src/caltrop/queue/lua/`; the worker that uses it is `src/caltrop/orchestrator/worker.py`.

The queue is written by hand on Redis Streams on purpose: it is the part of the project that shows
message-queue engineering, so there is no Celery or similar library hiding the hard parts.

## Words used here

| Word | Meaning |
|---|---|
| Stream | A Redis append-only log of messages (`XADD`). |
| Consumer group | A set of readers that share a stream: each message goes to one of them (`XREADGROUP`). A message stays *pending* until it is acknowledged (`XACK`). |
| Lease | A worker's claim on a run, with an expiry time. The worker renews it while the run is alive. |
| Attempt | One try at running a run. A run gets at most 3. The attempt number lives in the run record. |
| Fencing | Every write that changes a run carries the caller's attempt number, and is refused if a newer attempt exists. A worker that stalls and wakes up late cannot overwrite newer work. |
| Dead-letter stream (DLQ) | Where runs go when the system gives up on them, with a reason. Nothing is silently dropped. |
| At-least-once delivery | A message can be delivered more than once (after a crash), never zero times. Duplicates are made harmless by the scripts, so the *effect* happens once. |
| KEDA | Kubernetes Event-Driven Autoscaling. It reads the queue's backlog and drives a Horizontal Pod Autoscaler (HPA) that changes the number of worker pods. |

## Redis keys

| Key | Type | Holds |
|---|---|---|
| `caltrop:runs` | stream, group `workers` | One message per run waiting to be worked on |
| `caltrop:runs:delayed` | sorted set | Runs waiting out a retry delay, scored by when they are due |
| `caltrop:runs:dlq` | stream | Dead-lettered runs and unreadable messages, with the reason |
| `caltrop:grade` | stream, group `graders` | Finished runs waiting for the grader |
| `run:{id}` | hash | The run record: task, policy, state, attempt, worker, lease expiry, timestamps |
| `caltrop:run-index` | sorted set | Run ids by submit time (for `GET /runs`) |
| `audit:{id}:{attempt}:{source}` | list | The hash-chained audit lines the worker collected from each trusted source |
| `verdict:{id}` | string | The one verdict, as JSON |
| `llm:{id}` | stream | One record per model call, written by the gateway |
| `spend:*`, `gw:paused` | counters, flag | Model spend in micro-dollars per run and per bucket; the gateway's pause switch |

Redis runs as a StatefulSet with a password and `--appendonly yes` on an `emptyDir` volume: the data
survives a Redis process restart but not the pod being rescheduled. That is acceptable for a lab and
is stated in the README.

## States of a run

```
submit ─▶ queued ─▶ running (attempt n, worker, lease_until) ─▶ rollout_done ─▶ done (verdict stored)
              ▲              │ infrastructure failure, n < 3
              └── delayed ◀──┘
                             │ infrastructure failure, n = 3 / unknown id / unreadable message
                             └──────────────────────────────────────────▶ dead (in caltrop:runs:dlq)
```

*Infrastructure* failures are retried: an image that fails to pull, a Kubernetes API error, a pod that
never starts, an audit chain that does not check out, an upstream model API error. Failures of the
*agent* (a wrong answer, a timeout, a refusal) are valid results; they go to the grader and are
never retried.

## The eight scripts

Each multi-key change is one Lua script, so Redis runs it atomically.

| Script | Does |
|---|---|
| `submit.lua` | Creates the run record only if it does not exist yet, then adds the message. Submitting the same run id twice does nothing. |
| `start_attempt.lua` | Decides what to do with a delivered message: `run` (take the lease, attempt + 1), `dead` (already 3 attempts), `busy` (someone else holds a live lease), `skip` (already finished) or `missing` (unknown id). The run record's `attempt` field is the **only** retry counter, because Redis delivery counts reset when a message is re-added. |
| `heartbeat.lua` | Extends the lease, only for the attempt this worker owns. |
| `retry_later.lua` | Infrastructure failure: back to `queued`, into the delayed set, keeping the attempt count. |
| `promote_due.lua` | Moves due retries from the delayed set back onto the stream. Atomic, so two workers running it at once cannot both re-add the same run. |
| `handoff.lua` | The run finished and its audit chains checked out: queue it for grading, exactly once, and acknowledge the run message. |
| `commit_verdict.lua` | Stores the verdict only if none exists, marks the run `done`, acknowledges the grade message. Two graders racing on the same run still produce one verdict. |
| `dead_letter.lua` | Gives up on a run (or on an unreadable message): writes it to `caltrop:runs:dlq` with a reason and acknowledges it. |

## Timers

Values from `src/caltrop/common/config.py`:

| What | Value |
|---|---|
| Lease length | 90 s |
| Heartbeat (renews the lease and resets the message's idle time) | every 30 s |
| Reaper: `XAUTOCLAIM` messages idle for more than 90 s (a dead worker's runs) | every 15 s |
| Promoter: `promote_due.lua` | every 1 s |
| Janitor: deletes per-run Secrets older than 30 minutes (deleting the Secret deletes the run's pods) | every 60 s |
| Retry delay | 5 s × 2ⁿ, at most 120 s, plus up to 1 s of random jitter |
| Attempts before dead-lettering | 3 |
| Runs per worker pod (`WORKER_SLOTS`) | 2 |
| Graceful stop on SIGTERM (stop reading, finish in-flight runs) | up to 900 s |

## Autoscaling

`deploy/helm/caltrop/templates/worker.yaml` defines a KEDA `ScaledObject` with the `redis-streams`
scaler on stream `caltrop:runs`, group `workers`, `lagCount: "2"` (one more worker per two waiting
runs) and `activationLagCount: "1"`, between 1 and `worker.maxReplicas` pods (3 on kind, 4 on EKS).
A `TriggerAuthentication` gives KEDA the Redis password. Redis accepts connections from the `keda`
namespace for this.

Watch it: `make burst N=30 POLICY=cheat:1`, and in a second terminal
`kubectl -n caltrop-system get hpa,deploy -w`.

Measured on kind: a burst of 30 runs took the workers from 1 to 3 pods (the kind maximum) within
about 15 seconds, and the queue drained in 68 seconds. The samples are in
`reports/autoscale/kind.txt`.

## How it is tested

Against a real Redis (a throwaway `redis-server`, or the `redis:8` service in CI),
`tests/unit/test_queue.py`:

- `test_duplicate_submit_is_ignored`
- `test_heartbeat_prevents_takeover`: a live lease is not stolen by the reaper
- `test_reaper_redelivers_after_crash`: a dead worker's run goes to another worker as attempt 2
- `test_fencing_rejects_stale_attempt`: the old worker's late writes are refused
- `test_backoff_schedule`
- `test_attempt_counter_dead_letters_after_3_even_through_delayed_retries`
- `test_poison_message_is_dead_lettered`
- `test_promote_due_is_atomic_under_concurrency`
- `test_crash_before_handoff_still_grades_exactly_once`
- `test_grader_crash_still_one_verdict`

On a live cluster, `make chaos` (needs `worker.chaosEnabled=true` in the chart):

| Check | Passes when |
|---|---|
| Worker killed mid-run | The run finishes on attempt 2 with exactly one verdict |
| 3 injected infrastructure failures | The run is dead-lettered after the third, even though each retry went through the delayed set |
| Poison message | An unreadable message goes straight to the dead-letter stream |

Inspect the dead-letter stream with `scripts/with-api.sh uv run caltrop dlq ls`.
