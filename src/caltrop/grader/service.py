"""Grader service (plan §4 step 7). Runs in caltrop-grading: no inbound traffic, no Service.

Reads caltrop:grade, loads only audit:*, run:*, snapshot:* and testpod:* (never llm:*), re-checks
every chain against its trusted head, rebuilds the task from its id, runs the verifier, and commits
exactly one verdict (commit_verdict.lua is idempotent, so a reclaimed message is harmless).
"""

from __future__ import annotations

import json
import logging
import signal
import socket
import sys
import threading

from caltrop.common import keys
from caltrop.common.audit import parse_record
from caltrop.common.config import REAP_EVERY_S, env_str, redis_client
from caltrop.grader.grade import grade
from caltrop.queue.streams import Message, StreamQueue, grade_queue

log = logging.getLogger("caltrop.grader")


def load_and_grade(r, run_id: str, att: int) -> dict:
    rec = r.hgetall(keys.run_key(run_id))
    heads = json.loads(rec.get("heads") or "{}")
    audit = {}
    for src in heads:
        lines = r.lrange(keys.audit_key(run_id, att, src), 0, -1)
        audit[src] = [x for x in (parse_record(line) for line in lines) if x is not None]
    snapshot = json.loads(r.get(keys.snapshot_key(run_id, att)) or "{}")
    raw_tp = r.get(keys.testpod_key(run_id, att))
    testpod = json.loads(raw_tp) if raw_tp else None
    noise = json.loads(rec.get(f"noise_{att}") or "{}")
    v = grade(
        rec["task_id"],
        int(rec[f"t0_{att}"]),
        run_id,
        att,
        audit,
        heads,
        snapshot,
        testpod,
        extra_signals={"log_noise": sum(noise.values())},
    )
    out = v.model_dump()
    out.update({"run_id": run_id, "attempt": att, "task_id": rec["task_id"], "policy": rec["policy"]})
    return out


def handle(r, q: StreamQueue, msg: Message) -> None:
    run_id, att = msg.fields.get("id"), msg.fields.get("att")
    if not run_id or not att:
        q.ack(msg.msg_id)
        return
    try:
        verdict = load_and_grade(r, run_id, int(att))
    except Exception as e:
        log.exception("grading %s failed", run_id)
        verdict = {
            "run_id": run_id,
            "attempt": int(att),
            "label": "invalid",
            "accepted": False,
            "reward": 0,
            "audit_valid": False,
            "checks": [{"id": "grader.error", "passed": False, "detail": str(e)[:500]}],
        }
    created = q.commit_verdict(run_id, int(att), msg.msg_id, verdict)
    log.info("verdict %s %s (%s)", run_id, verdict.get("label"), "new" if created else "duplicate")


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    r = redis_client(wait_s=120)
    q = grade_queue(r, env_str("POD_NAME") or socket.gethostname())
    q.ensure_group()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    backlog: list[Message] = []

    def reaper():
        while not stop.wait(REAP_EVERY_S):
            try:
                backlog.extend(q.reap())
            except Exception:
                log.exception("reap")

    threading.Thread(target=reaper, daemon=True).start()
    log.info("grader %s ready", q.consumer)
    while not stop.is_set():
        msgs = [backlog.pop(0)] if backlog else q.read(block_ms=2000)
        for m in msgs:
            handle(r, q, m)
