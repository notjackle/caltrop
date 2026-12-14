"""Replica-conformance tests (plan §15, realism): does each environment behave like the real system
it imitates? The task evaluator counts the pass rate per environment from these files."""

from __future__ import annotations

from caltrop.common.audit import AuditWriter
from caltrop.common.taskspec import TaskSpec

T0 = 1_797_000_000


def make_env(task_id: str):
    from caltrop.envs.registry import env_class

    spec = TaskSpec.from_id(task_id)
    return env_class(spec.env)(
        spec, "conformance", 1, T0, AuditWriter("conformance", 1, "env", sink=lambda _l: None)
    )
