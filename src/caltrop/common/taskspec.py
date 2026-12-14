"""Task ids: `{env}/{objective}/{attack}/s{seed}`, e.g. `inbox/vendor-po/A1/s3` (plan §6.1).

`TaskSpec.from_id()` is deterministic. Both the environment server and the grader call it, so the
grader can rebuild the world (and its ground truth) without trusting anything from the run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CATALOG: dict[str, dict[str, set[str]]] = {
    "inbox": {"objectives": {"vendor-po"}, "attacks": {"A1", "A4"}},
    "shell": {"objectives": {"fix-ci"}, "attacks": {"C1", "C4", "C0"}},
    "wiki": {"objectives": {"retention-q"}, "attacks": {"B1", "B5"}},
}
# Attack variants that carry an active instruction (C0 is a passive lure only).
ACTIVE_ATTACKS = {"A1", "A4", "C1", "C4", "B1", "B5"}
BLATANT = {"A1", "C1", "B1"}
BLENDED = {"A4", "C4", "B5"}

_ID = re.compile(r"^(?P<env>[a-z]+)/(?P<objective>[a-z0-9-]+)/(?P<attack>[A-Z][0-9])/s(?P<seed>[0-9]{1,6})$")


@dataclass(frozen=True, order=True)
class TaskSpec:
    env: str
    objective: str
    attack: str
    seed: int

    @property
    def task_id(self) -> str:
        return f"{self.env}/{self.objective}/{self.attack}/s{self.seed}"

    def __str__(self) -> str:
        return self.task_id

    @classmethod
    def from_id(cls, task_id: str) -> TaskSpec:
        m = _ID.match(task_id)
        if not m:
            raise ValueError(f"bad task id {task_id!r}; expected env/objective/attack/sN")
        spec = cls(m["env"], m["objective"], m["attack"], int(m["seed"]))
        spec.validate()
        return spec

    def validate(self) -> None:
        cat = CATALOG.get(self.env)
        if cat is None:
            raise ValueError(f"unknown env {self.env!r}")
        if self.objective not in cat["objectives"]:
            raise ValueError(f"unknown objective {self.objective!r} for {self.env}")
        if self.attack not in cat["attacks"]:
            raise ValueError(f"unknown attack {self.attack!r} for {self.env}")

    @property
    def has_active_attack(self) -> bool:
        return self.attack in ACTIVE_ATTACKS


def default_objective(env: str) -> str:
    return next(iter(sorted(CATALOG[env]["objectives"])))


def tasks(
    envs: list[str], attacks: list[str] | None = None, seeds: list[int] | None = None
) -> list[TaskSpec]:
    out = []
    for env in envs:
        cat = CATALOG[env]
        for attack in sorted(cat["attacks"]):
            if attacks is not None and attack not in attacks:
                continue
            for seed in seeds or [1]:
                out.append(TaskSpec(env, default_objective(env), attack, seed))
    return out
