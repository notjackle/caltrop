"""Redis Streams queue (plan §4, §12). Hand-written on purpose: this is the message-queue evidence.

Delivery is at-least-once. Every multi-key state change is one Lua script, and every script that
changes a run checks the caller's attempt number ("fencing"), so a stalled worker that wakes up
late cannot overwrite newer work. The run record's `attempt` field is the only retry counter.

    queued -> running(attempt, worker, lease_until) -> rollout_done -> done
                                                      \\-> dead
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from importlib import resources

import redis

from caltrop.common import keys
from caltrop.common.config import LEASE_S, MAX_ATTEMPTS, REAP_MIN_IDLE_MS
from caltrop.common.schemas import RunRequest

SCRIPTS = [
    "submit",
    "start_attempt",
    "heartbeat",
    "retry_later",
    "promote_due",
    "handoff",
    "commit_verdict",
    "dead_letter",
]


def now_ms() -> int:
    return int(time.time() * 1000)


def backoff_ms(attempt: int, rnd: random.Random | None = None) -> int:
    """5 s * 2^n, at most 120 s, plus up to 1 s of jitter (plan §4)."""
    base = min(5_000 * (2**attempt), 120_000)
    return base + int((rnd or random).random() * 1000)


@dataclass
class Message:
    msg_id: str
    fields: dict[str, str]

    @property
    def run_id(self) -> str | None:
        return self.fields.get("id") or None


class Scripts:
    def __init__(self, r: redis.Redis):
        self._s = {}
        for name in SCRIPTS:
            src = resources.files("caltrop.queue").joinpath(f"lua/{name}.lua").read_text()
            self._s[name] = r.register_script(src)

    def __getattr__(self, name: str):
        try:
            return self._s[name]
        except KeyError:
            raise AttributeError(name) from None


class StreamQueue:
    """One stream + consumer group, used for both caltrop:runs (workers) and caltrop:grade (graders)."""

    def __init__(
        self, r: redis.Redis, stream: str, group: str, consumer: str, scripts: Scripts | None = None
    ):
        self.r = r
        self.stream = stream
        self.group = group
        self.consumer = consumer
        self.s = scripts or Scripts(r)
        self._reap_cursor = "0-0"

    # ------------------------------------------------------------------ setup / reads
    def ensure_group(self) -> None:
        try:
            self.r.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except redis.ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise

    def read(self, block_ms: int = 5000, count: int = 1) -> list[Message]:
        """XREADGROUP ... > : only messages never delivered to this group before."""
        resp = self.r.xreadgroup(self.group, self.consumer, {self.stream: ">"}, count=count, block=block_ms)
        out = []
        for _stream, entries in resp or []:
            for msg_id, fields in entries:
                out.append(Message(msg_id, fields or {}))
        return out

    def reap(self, min_idle_ms: int = REAP_MIN_IDLE_MS, count: int = 100) -> list[Message]:
        """Take over messages whose consumer went quiet: loop XAUTOCLAIM until the cursor is 0-0."""
        out: list[Message] = []
        cursor = "0-0"
        while True:
            resp = self.r.xautoclaim(
                self.stream, self.group, self.consumer, min_idle_ms, start_id=cursor, count=count
            )
            cursor, entries = resp[0], resp[1]
            for msg_id, fields in entries:
                if fields is None:  # deleted entry
                    continue
                out.append(Message(msg_id, fields))
            if cursor in ("0-0", b"0-0"):
                break
        return out

    def ack(self, msg_id: str) -> None:
        self.r.xack(self.stream, self.group, msg_id)

    def pending_count(self) -> int:
        info = self.r.xpending(self.stream, self.group)
        return int(info["pending"]) if isinstance(info, dict) else int(info[0])

    # ------------------------------------------------------------------ run lifecycle (runs stream)
    def submit(self, req: RunRequest) -> tuple[bool, str]:
        created, info = self.s.submit(
            keys=[keys.run_key(req.run_id), self.stream, keys.RUN_INDEX],
            args=[
                req.run_id,
                req.task_id,
                req.policy,
                req.model or "",
                req.bucket,
                json.dumps(req.chaos),
                now_ms(),
            ],
        )
        return bool(created), str(info)

    def start_attempt(
        self, run_id: str, lease_ms: int = LEASE_S * 1000, max_attempts: int = MAX_ATTEMPTS
    ) -> tuple[str, int]:
        action, attempt = self.s.start_attempt(
            keys=[keys.run_key(run_id)], args=[self.consumer, now_ms(), lease_ms, max_attempts]
        )
        return str(action), int(attempt)

    def heartbeat(self, msg_id: str, run_id: str, attempt: int, lease_ms: int = LEASE_S * 1000) -> bool:
        """Reset the message's idle time (without bumping its delivery count) and extend the lease."""
        self.r.xclaim(self.stream, self.group, self.consumer, 0, [msg_id], justid=True)
        return bool(
            self.s.heartbeat(keys=[keys.run_key(run_id)], args=[attempt, self.consumer, now_ms(), lease_ms])
        )

    def retry_later(
        self, run_id: str, attempt: int, msg_id: str, reason: str, delay_ms: int | None = None
    ) -> bool:
        due = now_ms() + (delay_ms if delay_ms is not None else backoff_ms(attempt))
        return bool(
            self.s.retry_later(
                keys=[keys.run_key(run_id), keys.DELAYED_ZSET, self.stream],
                args=[run_id, attempt, msg_id, due, self.group, reason[:500]],
            )
        )

    def promote_due(self, limit: int = 100) -> int:
        return int(self.s.promote_due(keys=[keys.DELAYED_ZSET, self.stream], args=[now_ms(), limit]))

    def handoff(self, run_id: str, attempt: int, msg_id: str, heads: dict) -> bool:
        return bool(
            self.s.handoff(
                keys=[keys.run_key(run_id), keys.GRADE_STREAM, self.stream],
                args=[run_id, attempt, msg_id, self.group, json.dumps(heads, sort_keys=True), now_ms()],
            )
        )

    def dead_letter(self, run_id: str | None, reason: str, msg_id: str) -> None:
        self.s.dead_letter(
            keys=[keys.run_key(run_id or "_poison"), keys.DLQ_STREAM, self.stream],
            args=[run_id or "", reason[:500], msg_id, self.group, now_ms()],
        )

    # ------------------------------------------------------------------ grading (grade stream)
    def commit_verdict(self, run_id: str, attempt: int, msg_id: str, verdict: dict) -> bool:
        return bool(
            self.s.commit_verdict(
                keys=[keys.verdict_key(run_id), keys.run_key(run_id), self.stream],
                args=[
                    json.dumps(verdict, sort_keys=True),
                    msg_id,
                    self.group,
                    attempt,
                    verdict.get("label", ""),
                    now_ms(),
                ],
            )
        )


def run_queue(r: redis.Redis, consumer: str) -> StreamQueue:
    return StreamQueue(r, keys.RUNS_STREAM, keys.RUNS_GROUP, consumer)


def grade_queue(r: redis.Redis, consumer: str) -> StreamQueue:
    return StreamQueue(r, keys.GRADE_STREAM, keys.GRADE_GROUP, consumer)
