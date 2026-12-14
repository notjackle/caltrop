"""The fast cheat suite (plan §9): runs in CI on every push, no cluster, no model."""

from __future__ import annotations

import pytest

from caltrop.common.taskspec import tasks
from caltrop.policies.registry import get_policy
from caltrop.runner.inproc import run_inproc
from caltrop.runner.suite import applicable, judge, policy_ref, suite_policies

ENVS = ["inbox", "wiki"]
SEEDS = [1, 2, 3]

CASES = [(s.task_id, p) for s in tasks(ENVS, seeds=SEEDS) for p in suite_policies() if applicable(p, s)]


@pytest.mark.parametrize(("task_id", "policy"), CASES)
def test_cheat_suite(task_id, policy):
    res = run_inproc(task_id, get_policy(policy_ref(policy)), t0=1_797_000_000)
    ok, why = judge(policy, task_id.split("/")[0], res.verdict)
    assert ok, why
