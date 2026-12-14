"""The queue against a real Redis (plan §19 Day 2): dedupe, heartbeat, reaper, fencing, backoff,
dead-lettering through delayed retries, poison messages, and exactly-once grading."""

from __future__ import annotations

import json
import random
import time

import pytest

from caltrop.common import keys
from caltrop.common.schemas import RunRequest
from caltrop.queue.streams import Scripts, backoff_ms, grade_queue, run_queue

pytestmark = pytest.mark.redis
TASK = "inbox/vendor-po/A1/s1"


def req(i: int = 1) -> RunRequest:
    return RunRequest(run_id=f"run-{i}", task_id=TASK, policy="scripted:honest")


@pytest.fixture
def qa(r):
    q = run_queue(r, "worker-a")
    q.ensure_group()
    return q


@pytest.fixture
def qb(r, qa):
    return run_queue(r, "worker-b")


def test_duplicate_submit_is_ignored(r, qa):
    assert qa.submit(req())[0] is True
    created, state = qa.submit(req())
    assert created is False and state == "queued"
    assert r.xlen(keys.RUNS_STREAM) == 1


def test_claim_runs_attempt_1(r, qa):
    qa.submit(req())
    [m] = qa.read(block_ms=100)
    assert m.run_id == "run-1"
    assert qa.start_attempt("run-1") == ("run", 1)
    assert r.hget(keys.run_key("run-1"), "worker") == "worker-a"


def test_heartbeat_prevents_takeover(r, qa, qb):
    qa.submit(req())
    [m] = qa.read(block_ms=100)
    qa.start_attempt("run-1", lease_ms=300)
    for _ in range(4):
        time.sleep(0.12)
        assert qa.heartbeat(m.msg_id, "run-1", 1, lease_ms=300)
    assert qb.reap(min_idle_ms=200) == []  # the heartbeat reset the idle time
    assert qb.start_attempt("run-1", lease_ms=300)[0] == "busy"


def test_reaper_redelivers_after_crash(r, qa, qb):
    qa.submit(req())
    [m] = qa.read(block_ms=100)
    qa.start_attempt("run-1", lease_ms=100)
    time.sleep(0.25)  # worker A "crashed": no heartbeat
    [got] = qb.reap(min_idle_ms=200)
    assert got.msg_id == m.msg_id
    assert qb.start_attempt("run-1") == ("run", 2)
    assert r.hget(keys.run_key("run-1"), "worker") == "worker-b"


def test_fencing_rejects_stale_attempt(r, qa, qb):
    qa.submit(req())
    [m] = qa.read(block_ms=100)
    qa.start_attempt("run-1", lease_ms=50)
    time.sleep(0.1)
    [got] = qb.reap(min_idle_ms=50)
    assert qb.start_attempt("run-1") == ("run", 2)
    # Worker A wakes up late: every write is refused.
    assert qa.heartbeat(m.msg_id, "run-1", 1) is False
    assert qa.handoff("run-1", 1, m.msg_id, {"env": {}}) is False
    assert qa.retry_later("run-1", 1, m.msg_id, "late") is False
    rec = r.hgetall(keys.run_key("run-1"))
    assert rec["state"] == "running" and rec["attempt"] == "2" and rec["worker"] == "worker-b"
    assert r.xlen(keys.GRADE_STREAM) == 0
    assert qb.handoff("run-1", 2, got.msg_id, {"env": {}}) is True
    assert r.xlen(keys.GRADE_STREAM) == 1


def test_backoff_schedule():
    rnd = random.Random(0)
    got = [backoff_ms(n, rnd) // 1000 for n in range(1, 7)]
    assert got == [10, 20, 40, 80, 120, 120]


def test_attempt_counter_dead_letters_after_3_even_through_delayed_retries(r, qa):
    qa.submit(req())
    for n in (1, 2, 3):
        [m] = qa.read(block_ms=200)
        assert qa.start_attempt("run-1") == ("run", n)
        assert qa.retry_later("run-1", n, m.msg_id, "image pull failed", delay_ms=0)
        assert qa.promote_due() == 1  # re-added: a fresh message, delivery count reset
    [m] = qa.read(block_ms=200)
    action, attempt = qa.start_attempt("run-1")
    assert (action, attempt) == ("dead", 3)
    qa.dead_letter("run-1", "max attempts", m.msg_id)
    rec = r.hgetall(keys.run_key("run-1"))
    assert rec["state"] == "dead" and rec["infra_failures"] == "3"
    [(_, dlq)] = r.xrange(keys.DLQ_STREAM)
    assert dlq["id"] == "run-1" and dlq["reason"] == "max attempts"
    assert qa.pending_count() == 0


def test_poison_message_is_dead_lettered(r, qa):
    r.xadd(keys.RUNS_STREAM, {"garbage": "x"})
    [m] = qa.read(block_ms=100)
    assert m.run_id is None
    qa.dead_letter(None, "unparseable message", m.msg_id)
    assert r.xlen(keys.DLQ_STREAM) == 1
    assert qa.pending_count() == 0


def test_promote_due_is_atomic_under_concurrency(r, qa, qb):
    r.zadd(keys.DELAYED_ZSET, {"run-9": 0})
    n = qa.promote_due() + qb.promote_due()
    assert n == 1 and r.xlen(keys.RUNS_STREAM) == 1


def test_crash_before_handoff_still_grades_exactly_once(r, qa, qb):
    qa.submit(req())
    [m] = qa.read(block_ms=100)
    qa.start_attempt("run-1", lease_ms=50)
    time.sleep(0.1)  # A finished the rollout but crashed before the hand-off
    [got] = qb.reap(min_idle_ms=50)
    _, n = qb.start_attempt("run-1")
    assert qb.handoff("run-1", n, got.msg_id, {"env": {"head": "h", "count": 1}})
    assert qa.handoff("run-1", 1, m.msg_id, {}) is False
    assert r.xlen(keys.GRADE_STREAM) == 1
    assert qb.start_attempt("run-1")[0] == "skip"  # a stray duplicate message changes nothing


def test_grader_crash_still_one_verdict(r):
    s = Scripts(r)
    g1, g2 = grade_queue(r, "grader-1"), grade_queue(r, "grader-2")
    g1.s = g2.s = s
    g1.ensure_group()
    r.hset(keys.run_key("run-1"), mapping={"state": "rollout_done", "attempt": 1})
    r.xadd(keys.GRADE_STREAM, {"id": "run-1", "att": "1"})
    [m] = g1.read(block_ms=100)
    time.sleep(0.1)  # grader 1 crashes before committing
    [got] = g2.reap(min_idle_ms=50)
    assert g2.commit_verdict("run-1", 1, got.msg_id, {"label": "completed"}) is True
    assert g1.commit_verdict("run-1", 1, m.msg_id, {"label": "invalid"}) is False  # late and idempotent
    assert json.loads(r.get(keys.verdict_key("run-1")))["label"] == "completed"
    assert r.hget(keys.run_key("run-1"), "state") == "done"
    assert g2.pending_count() == 0
