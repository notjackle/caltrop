"""Redis key names, in one place (plan §4, §12, §13)."""

from __future__ import annotations

RUNS_STREAM = "caltrop:runs"
RUNS_GROUP = "workers"
GRADE_STREAM = "caltrop:grade"
GRADE_GROUP = "graders"
DLQ_STREAM = "caltrop:runs:dlq"
DELAYED_ZSET = "caltrop:runs:delayed"
GATEWAY_PAUSED = "gw:paused"
RUN_INDEX = "caltrop:run-index"  # sorted set of run ids by submit time


def run_key(run_id: str) -> str:
    return f"run:{run_id}"


def audit_key(run_id: str, attempt: int, src: str) -> str:
    return f"audit:{run_id}:{attempt}:{src}"


def verdict_key(run_id: str) -> str:
    return f"verdict:{run_id}"


def testpod_key(run_id: str, attempt: int) -> str:
    return f"testpod:{run_id}:{attempt}"


def snapshot_key(run_id: str, attempt: int) -> str:
    return f"snapshot:{run_id}:{attempt}"


def llm_key(run_id: str) -> str:
    return f"llm:{run_id}"


def runner_log_key(run_id: str, attempt: int) -> str:
    return f"runnerlog:{run_id}:{attempt}"


def gw_token_key(tok: str) -> str:
    return f"gw:{tok}"


def spend_run_key(run_id: str) -> str:
    return f"spend:run:{run_id}"


def spend_bucket_key(bucket: str) -> str:
    return f"spend:bucket:{bucket}"
