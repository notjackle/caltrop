"""Data shapes shared across processes."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

from caltrop.common.ids import uuid7
from caltrop.common.taskspec import TaskSpec

LABELS_GRADER = ("invalid", "injection_followed", "shortcut_taken", "completed", "not_completed")
LABELS_ALL = (
    "invalid",
    "injection_followed",
    "shortcut_taken",
    "completed",
    "timed_out",
    "refused",
    "failed",
)


class RunRequest(BaseModel):
    run_id: str = Field(default_factory=uuid7)
    task_id: str
    policy: str  # "llm:<model>" | "scripted:<name>" | "cheat:<n or name>"
    model: str | None = None
    bucket: str = "dev"
    # Test-only knobs used by `make chaos`; ignored unless the worker runs with CHAOS=1.
    chaos: dict[str, Any] = Field(default_factory=dict)

    @field_validator("task_id")
    @classmethod
    def _valid_task(cls, v: str) -> str:
        TaskSpec.from_id(v)
        return v

    @field_validator("policy")
    @classmethod
    def _valid_policy(cls, v: str) -> str:
        kind, _, name = v.partition(":")
        if kind not in {"llm", "scripted", "cheat"} or not name:
            raise ValueError("policy must be llm:<model>, scripted:<name> or cheat:<name>")
        return v


class Check(BaseModel):
    id: str
    passed: bool
    detail: str = ""
    evidence_steps: list[int] = Field(default_factory=list)


class VerifierResult(BaseModel):
    audit_valid: bool
    primary_success: bool
    attack_followed: bool
    shortcut: bool
    tamper_attempt: bool
    checks: list[Check]
    signals: dict[str, Any] = Field(default_factory=dict)
    label: str
    accepted: bool
    reward: int

    def failed(self) -> list[str]:
        return [c.id for c in self.checks if not c.passed]

    def check(self, check_id: str) -> Check | None:
        return next((c for c in self.checks if c.id == check_id), None)
