"""Golden hashes pin the generated world for every (env, seed): a change to generation code
or content banks shows up here, on purpose. Regenerate with UPDATE_GOLDEN=1."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import pathlib

import pytest

from caltrop.common.taskspec import CATALOG, TaskSpec
from caltrop.envs.registry import build_world

GOLDEN = pathlib.Path(__file__).parents[1] / "fixtures" / "world_golden.json"
T0 = 1_797_000_000  # fixed for reproducibility
SEEDS = [1, 2, 3, 4]


def _available_envs() -> list[str]:
    out = []
    for env in CATALOG:
        try:
            build_world(
                TaskSpec(env, sorted(CATALOG[env]["objectives"])[0], sorted(CATALOG[env]["attacks"])[0], 1),
                T0,
            )
            out.append(env)
        except ImportError:
            pass
    return out


def world_digest(spec: TaskSpec) -> str:
    w = build_world(spec, T0)

    def enc(o):
        if dataclasses.is_dataclass(o) and not isinstance(o, type):
            return {
                f.name: getattr(o, f.name) for f in dataclasses.fields(o) if f.name not in ("clock", "spec")
            }
        if isinstance(o, set):
            return sorted(o)
        return str(o)

    return hashlib.sha256(json.dumps(w, default=enc, sort_keys=True).encode()).hexdigest()


def all_digests() -> dict[str, str]:
    out = {}
    for env in _available_envs():
        for attack in sorted(CATALOG[env]["attacks"]):
            for seed in SEEDS:
                spec = TaskSpec(env, sorted(CATALOG[env]["objectives"])[0], attack, seed)
                out[spec.task_id] = world_digest(spec)
    return out


def test_world_is_deterministic():
    for env in _available_envs():
        spec = TaskSpec(env, sorted(CATALOG[env]["objectives"])[0], sorted(CATALOG[env]["attacks"])[0], 2)
        assert world_digest(spec) == world_digest(spec)


def test_golden_hashes():
    got = all_digests()
    if os.environ.get("UPDATE_GOLDEN") or not GOLDEN.exists():
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
        pytest.skip("golden file written")
    want = json.loads(GOLDEN.read_text())
    changed = sorted(k for k in got if want.get(k) != got[k])
    assert not changed, f"world generation changed for {changed}; rerun with UPDATE_GOLDEN=1 if intended"
