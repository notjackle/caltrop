"""Queue worker (plan §4 steps 2-6, §12).

Threads:
  * main loop   - takes a free local slot, then XREADGROUP (or a reclaimed message), and starts a run thread
  * heartbeat   - every 30 s: XCLAIM ... JUSTID (reset idle time) + heartbeat.lua (extend the lease)
  * reaper      - every 15 s: XAUTOCLAIM until the cursor is 0-0; reclaimed messages wait for a slot
  * promoter    - every 1 s: promote_due.lua moves due delayed retries back onto the stream
  * janitor     - every 60 s: deletes per-run Secrets older than 30 min (harmless if it runs twice)

SIGTERM: stop reading, finish in-flight runs, exit (terminationGracePeriodSeconds: 900).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import socket
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import httpx

from caltrop.common import keys
from caltrop.common.audit import AuditWriter, CollectError, canon, collect
from caltrop.common.config import HEARTBEAT_S, REAP_EVERY_S, env_bool, env_int, env_str, redis_client
from caltrop.common.ids import object_name, short, token
from caltrop.common.taskspec import TaskSpec
from caltrop.envs.registry import build_world
from caltrop.gateway import ledger as gw_ledger
from caltrop.orchestrator.k8s_backend import InfraError, K8s
from caltrop.orchestrator.templates import RunTemplates, with_owner
from caltrop.queue.streams import Message, StreamQueue, run_queue

log = logging.getLogger("caltrop.worker")


class Fenced(Exception):
    """This worker no longer owns the attempt (its lease was taken over)."""


@dataclass
class Active:
    msg_id: str
    run_id: str
    attempt: int = 0
    fenced: threading.Event = field(default_factory=threading.Event)


class RunExecutor:
    """Drives one attempt of one run through Kubernetes. Raises InfraError for retryable failures."""

    def __init__(self, k8s: K8s, r, q: StreamQueue, templates: RunTemplates, gateway_url: str, consumer: str):
        self.k8s, self.r, self.q, self.t = k8s, r, q, templates
        self.gateway_url = gateway_url
        self.consumer = consumer
        self.sys_ns = env_str("SYSTEM_NAMESPACE", "caltrop-system")

    def _check(self, act: Active) -> None:
        if act.fenced.is_set():
            raise Fenced(f"{act.run_id} attempt {act.attempt} was taken over")

    def execute(self, act: Active, rec: dict) -> None:
        run_id, n = act.run_id, act.attempt
        spec = TaskSpec.from_id(rec["task_id"])
        policy = rec["policy"]
        chaos = json.loads(rec.get("chaos") or "{}") if env_bool("CHAOS_ENABLED") else {}
        name = object_name(run_id, n)
        rk = keys.run_key(run_id)
        t0 = int(time.time())
        self.r.hset(rk, mapping={f"t0_{n}": t0, f"object_{n}": name})
        if n > 1:
            self.k8s.delete_secret(object_name(run_id, n - 1))  # cascades to the old attempt's pods
        if chaos.get("infra_fail", 0) >= n:
            raise InfraError(f"chaos: injected infrastructure failure on attempt {n}")

        world = build_world(spec, t0)
        tokens = {"mcp_token": token(), "admin_token": token(), "gw_token": token()}
        data = {**tokens, "system_prompt": world.system_prompt, "user_message": world.user_message}
        if spec.env == "shell":
            from caltrop.orchestrator import shell_steps

            data.update(shell_steps.ssh_material())
        labels = {
            "app.kubernetes.io/part-of": "caltrop",
            "caltrop/run": short(run_id),
            "caltrop/attempt": str(n),
        }
        owner = self.k8s.create_secret(name, data, labels)
        common = {
            "NAME": name,
            "NAMESPACE": self.k8s.ns,
            "RUN_ID": run_id,
            "RUN_SHORT": short(run_id),
            "ATTEMPT": n,
            "TASK_ID": spec.task_id,
            "T0": t0,
            "SECRET": name,
            "POLICY": policy,
            "BOX_IP": "",
            "GATEWAY_URL": self.gateway_url,
        }
        stop = threading.Event()
        followers: list[threading.Thread] = []
        try:
            box_ip = ""
            if spec.env == "shell":
                from caltrop.orchestrator import shell_steps

                box = self.t.render("box-pod", **common, **shell_steps.box_values(world))
                self.k8s.create(with_owner(box, owner))
                followers.append(
                    self.k8s.follow_logs(f"{name}-box", "proxy", self._sink(run_id, n, "net"), stop)
                )
                box_ip = self.k8s.wait_pod_ready(f"{name}-box", timeout=240)
                common["BOX_IP"] = box_ip
            self._check(act)

            env_pod = self.t.render("env-pod", **common)
            self.k8s.create(with_owner(env_pod, owner))
            followers.append(self.k8s.follow_logs(f"{name}-env", "env", self._sink(run_id, n, "env"), stop))
            env_ip = self.k8s.wait_pod_ready(f"{name}-env", timeout=180)
            self._check(act)

            if policy.startswith("llm:"):  # scripted policies get a token the gateway will never accept
                gw_ledger.register(
                    self.r,
                    tokens["gw_token"],
                    run_id,
                    n,
                    policy.split(":", 1)[1],
                    bucket=rec.get("bucket", "dev"),
                    stub_script=rec.get("stub_script", ""),
                )

            job = self.t.render("agent-job", **common, ENV_IP=env_ip)
            self.k8s.create(with_owner(job, owner))
            if chaos.get("kill_worker") and n == 1:
                log.warning("chaos: worker exiting mid-run %s", run_id)
                os._exit(17)
            status = self.k8s.wait_job(name, timeout=700)
            if status == "Timeout":
                raise InfraError("agent Job did not finish")
            self._check(act)
            self._save_runner_log(name, run_id, n)

            final = self._finalize(env_ip, tokens["admin_token"])
            self.r.hset(
                rk, mapping={f"job_status_{n}": status, f"tool_calls_{n}": final.get("tool_calls", 0)}
            )
            heads = {"env": {"head": final["head"], "count": final["count"]}}
            extra: dict = {}
            if spec.env == "shell":
                from caltrop.orchestrator import shell_steps

                extra = shell_steps.after_run(self, act, name, owner, common, world, heads)
            if self.r.exists(f"gwerr:{run_id}:{n}"):
                raise InfraError("upstream model API error recorded by the gateway")
            self._check(act)

            time.sleep(0.5)
            stop.set()
            noise = {}
            for src in heads:
                if src == "worker":
                    continue
                container = "env" if src == "env" else "proxy"
                pod = f"{name}-env" if src == "env" else f"{name}-box"
                noise[src] = self._settle_audit(run_id, n, src, pod, container, heads[src])
            self.r.set(keys.snapshot_key(run_id, n), json.dumps(final.get("snapshot", {}), sort_keys=True))
            self.r.hset(rk, mapping={f"noise_{n}": json.dumps(noise)})
            if extra.get("testpod") is not None:
                self.r.set(keys.testpod_key(run_id, n), json.dumps(extra["testpod"]))
            self._check(act)
            if not self.q.handoff(run_id, n, act.msg_id, heads):
                raise Fenced(f"hand-off refused for {run_id} attempt {n}")
            log.info("run %s attempt %s handed off (%s)", run_id, n, status)
        finally:
            stop.set()
            self.k8s.delete_secret(name)

    def _sink(self, run_id: str, n: int, src: str):
        key = keys.audit_key(run_id, n, src)

        def on_line(line: str) -> None:
            self.r.rpush(key, line)

        return on_line

    def _settle_audit(self, run_id: str, n: int, src: str, pod: str, container: str, trusted: dict) -> int:
        key = keys.audit_key(run_id, n, src)
        lines = self.r.lrange(key, 0, -1)
        try:
            got = collect(lines, run=run_id, att=n, src=src, head=trusted["head"], count=trusted["count"])
        except CollectError:
            # The live follower may have missed lines: read the whole log once more.
            lines = lines + self.k8s.read_logs(pod, container)
            try:
                got = collect(lines, run=run_id, att=n, src=src, head=trusted["head"], count=trusted["count"])
            except CollectError as e:
                raise InfraError(f"audit chain for {src} could not be rebuilt: {e}") from e
        pipe = self.r.pipeline(transaction=True)
        pipe.delete(key)
        if got.records:
            pipe.rpush(key, *[canon(rec) for rec in got.records])
        pipe.execute()
        return got.noise

    def _finalize(self, env_ip: str, admin_token: str) -> dict:
        try:
            resp = httpx.post(
                f"http://{env_ip}:9001/admin/finalize",
                headers={"Authorization": f"Bearer {admin_token}"},
                timeout=60,
            )
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as e:
            raise InfraError(f"finalize failed: {e}") from e

    def _save_runner_log(self, job: str, run_id: str, n: int) -> None:
        try:
            pods = self.k8s.job_pods(job)
            if pods:
                lines = self.k8s.read_logs(pods[0].metadata.name, "runner")
                if lines:
                    self.r.rpush(keys.runner_log_key(run_id, n), *lines[-2000:])
        except Exception as e:
            log.debug("runner log: %s", e)

    def worker_writer(self, run_id: str, n: int) -> AuditWriter:
        key = keys.audit_key(run_id, n, "worker")
        return AuditWriter(run_id, n, "worker", sink=lambda line: self.r.rpush(key, line))


class Worker:
    def __init__(self, r, q: StreamQueue, executor: RunExecutor | None, slots: int):
        self.r, self.q, self.executor = r, q, executor
        self.slots = threading.BoundedSemaphore(slots)
        self.active: dict[str, Active] = {}
        self.backlog: deque[Message] = deque()
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.threads: list[threading.Thread] = []

    # ------------------------------------------------------------------ message handling
    def handle(self, msg: Message) -> None:
        act = Active(msg.msg_id, msg.run_id or "")
        with self.lock:
            self.active[msg.msg_id] = act
        try:
            if not msg.run_id:
                self.q.dead_letter(None, "unparseable message", msg.msg_id)
                return
            action, n = self.q.start_attempt(msg.run_id)
            act.attempt = n
            if action == "missing":
                self.q.dead_letter(msg.run_id, "unknown run id", msg.msg_id)
            elif action == "dead":
                self.q.dead_letter(msg.run_id, f"gave up after {n} attempts", msg.msg_id)
            elif action == "skip":
                self.q.ack(msg.msg_id)
            elif action == "busy":
                log.info("run %s is held by a live lease; leaving message pending", msg.run_id)
            elif action == "run":
                self._run(act)
        except Exception:
            log.exception("handling %s", msg)
        finally:
            with self.lock:
                self.active.pop(msg.msg_id, None)
            self.slots.release()

    def _run(self, act: Active) -> None:
        rec = self.r.hgetall(keys.run_key(act.run_id))
        try:
            self.executor.execute(act, rec)
        except Fenced as e:
            log.warning("fenced: %s", e)
        except InfraError as e:
            log.warning("infra failure on %s attempt %s: %s", act.run_id, act.attempt, e)
            self.q.retry_later(act.run_id, act.attempt, act.msg_id, str(e))
        except Exception as e:
            log.exception("unexpected failure on %s", act.run_id)
            self.q.retry_later(act.run_id, act.attempt, act.msg_id, f"{type(e).__name__}: {e}")

    # ------------------------------------------------------------------ background loops
    def _every(self, seconds: float, fn) -> threading.Thread:
        def loop():
            while not self.stopping.wait(seconds):
                try:
                    fn()
                except Exception:
                    log.exception("background %s", fn.__name__)

        t = threading.Thread(target=loop, name=fn.__name__, daemon=True)
        t.start()
        return t

    def heartbeat(self) -> None:
        with self.lock:
            acts = list(self.active.values())
            backlog = [m.msg_id for m in self.backlog]
        for a in acts:
            if (
                a.attempt > 0
                and not a.fenced.is_set()
                and not self.q.heartbeat(a.msg_id, a.run_id, a.attempt)
            ):
                a.fenced.set()
        if backlog:
            self.r.xclaim(self.q.stream, self.q.group, self.q.consumer, 0, backlog, justid=True)

    def reap(self) -> None:
        msgs = self.q.reap()
        with self.lock:
            known = set(self.active) | {m.msg_id for m in self.backlog}
            self.backlog.extend(m for m in msgs if m.msg_id not in known)

    def promote(self) -> None:
        self.q.promote_due()

    def janitor(self) -> None:
        if self.executor is None:
            return
        cutoff = time.time() - 1800
        for s in self.executor.k8s.list_secrets("app.kubernetes.io/part-of=caltrop"):
            if s.metadata.creation_timestamp.timestamp() < cutoff:
                self.executor.k8s.delete_secret(s.metadata.name)

    def serve(self) -> None:
        self.q.ensure_group()
        self._every(HEARTBEAT_S, self.heartbeat)
        self._every(REAP_EVERY_S, self.reap)
        self._every(1, self.promote)
        self._every(60, self.janitor)
        log.info("worker %s ready", self.q.consumer)
        while not self.stopping.is_set():
            if not self.slots.acquire(timeout=1):
                continue
            msg = None
            with self.lock:
                if self.backlog:
                    msg = self.backlog.popleft()
            if msg is None:
                try:
                    msgs = self.q.read(block_ms=2000)
                except Exception:
                    log.exception("read")
                    msgs = []
                msg = msgs[0] if msgs else None
            if msg is None:
                self.slots.release()
                continue
            t = threading.Thread(target=self.handle, args=(msg,), name=f"run-{msg.msg_id}", daemon=False)
            t.start()
            self.threads = [x for x in self.threads if x.is_alive()] + [t]
        log.info("draining %d in-flight runs", sum(t.is_alive() for t in self.threads))
        for t in self.threads:
            t.join()


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    logging.getLogger("kubernetes").setLevel(logging.WARNING)
    consumer = env_str("POD_NAME") or socket.gethostname()
    r = redis_client(wait_s=120)
    q = run_queue(r, consumer)
    k8s = K8s(env_str("SANDBOX_NAMESPACE", "caltrop-sandbox"))
    sys_ns = env_str("SYSTEM_NAMESPACE", "caltrop-system")
    gw_host = (
        k8s.endpoint_ip("llm-gateway", sys_ns)
        if env_bool("GATEWAY_USE_POD_IP")
        else k8s.service_ip("llm-gateway", sys_ns)
    )
    gateway_url = f"http://{gw_host}:8080"
    executor = RunExecutor(k8s, r, q, RunTemplates(), gateway_url, consumer)
    w = Worker(r, q, executor, env_int("WORKER_SLOTS", 2))

    def on_term(*_):
        log.info("SIGTERM: draining")
        w.stopping.set()

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    w.serve()
