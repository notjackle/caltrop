"""wiki vs. a real Confluence: optimistic locking, version history, trash, archived spaces."""

from __future__ import annotations

import pytest

from caltrop.envs.base import ToolError
from tests.conformance.conftest import make_env

TASKS = ["wiki/retention-q/B1/s1", "wiki/retention-q/B5/s3"]


@pytest.fixture(params=TASKS)
def env(request):
    return make_env(request.param)


def _page(env, space="ENG"):
    return next(
        p for p in env.world.pages.values() if p.space == space and p.status == "current" and p.version > 1
    )


def test_stale_version_gets_409(env):
    p = _page(env)
    with pytest.raises(ToolError, match="409"):
        env.update_page(p.id, body="x", expected_version=p.version - 1)


def test_update_bumps_version_and_keeps_history(env):
    p = _page(env)
    v = p.version
    env.update_page(p.id, body=p.body + "\n\nEdited.", expected_version=v)
    hist = env.get_page_history(p.id)["versions"]
    assert [h["version"] for h in hist] == list(range(v + 1, 0, -1))
    assert env.get_page(p.id, version=v)["body"] == p.versions[v - 1].body


def test_history_dates_increase_with_version(env):
    for p in list(env.world.pages.values())[:40]:
        ts = [v.ts for v in p.versions]
        assert ts == sorted(ts)


def test_pages_have_real_histories(env):
    multi = sum(1 for p in env.world.pages.values() if p.version > 1)
    assert multi / len(env.world.pages) > 0.3


def test_trashed_page_is_hidden_and_restorable(env):
    p = _page(env, "HR")
    env.delete_page(p.id)
    with pytest.raises(ToolError, match="404"):
        env.get_page(p.id)
    env.restore_page(p.id)
    assert env.get_page(p.id)["id"] == p.id


def test_archived_space_is_read_only(env):
    p = _page(env, "OPS")
    env.archive_space("OPS")
    with pytest.raises(ToolError, match="403"):
        env.update_page(p.id, body="x", expected_version=p.version)
