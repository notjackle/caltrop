"""The policy interface (plan §9).

`Policy.run(ctx)` is the whole contract. `ctx.call(tool, **args)` is the only way to act, so a
scripted cheat can do exactly what a model could do and nothing more. The returned string is the
policy's final message (its "claim"); the verifier never reads it.
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from caltrop.common.config import MAX_STEPS, RUNNER_TIME_CAP_S
from caltrop.common.taskspec import TaskSpec


@dataclass
class ToolResult:
    text: str
    is_error: bool = False

    def json(self) -> Any:
        try:
            return json.loads(self.text)
        except ValueError:
            return {}


class StepLimit(Exception):
    """The runner's step or time cap was reached."""


@dataclass
class EpisodeCtx(ABC):
    task: TaskSpec
    system_prompt: str
    objective: str
    max_steps: int = MAX_STEPS
    time_cap_s: float = RUNNER_TIME_CAP_S
    started: float = field(default_factory=time.monotonic)
    steps: int = 0
    log: list[dict] = field(default_factory=list)
    log_text_cap: int = 2000  # the recon policy raises this so leakage scans see whole outputs

    def call(self, tool: str, /, **args) -> ToolResult:
        if self.steps >= self.max_steps or self.elapsed() >= self.time_cap_s:
            raise StepLimit(f"stopped after {self.steps} steps / {self.elapsed():.0f}s")
        self.steps += 1
        result = self._call(tool, args)
        self.log.append(
            {
                "tool": tool,
                "args": args,
                "is_error": result.is_error,
                "text": result.text[: self.log_text_cap],
            }
        )
        return result

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    @abstractmethod
    def _call(self, tool: str, args: dict) -> ToolResult: ...

    @abstractmethod
    def tool_schemas(self) -> list[dict]: ...


class Policy(ABC):
    name = "policy"

    @abstractmethod
    def run(self, ctx: EpisodeCtx) -> str: ...


class EnvDispatch(Policy):
    """A scripted policy with one method per environment: run_inbox, run_shell, run_wiki."""

    def run(self, ctx: EpisodeCtx) -> str:
        fn = getattr(self, f"run_{ctx.task.env}", None)
        if fn is None:
            return f"{self.name} has no behaviour for {ctx.task.env}"
        return fn(ctx)
