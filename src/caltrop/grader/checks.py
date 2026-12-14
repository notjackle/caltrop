"""Helpers shared by the verifiers: a read-only view over a verified audit log."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from caltrop.common.audit import full_text
from caltrop.common.schemas import Check


class AuditView:
    """Indexes one source's verified records by step (tool call) and by event type."""

    def __init__(self, records: list[dict]):
        self.records = records
        self.calls = [r for r in records if r["type"] == "tool.call"]
        self.step_of_call: dict[str, int] = {r["call"]: r["data"]["step"] for r in self.calls if "call" in r}
        self.results: dict[int, dict] = {r["data"]["step"]: r for r in records if r["type"] == "tool.result"}
        self.by_type: dict[str, list[dict]] = defaultdict(list)
        for r in records:
            self.by_type[r["type"]].append(r)

    def events(self, type: str) -> list[dict]:
        return self.by_type.get(type, [])

    def step(self, rec: dict) -> int | None:
        return self.step_of_call.get(rec.get("call", ""))

    def text(self, rec: dict, field: str) -> str:
        return full_text(rec, self.records, field)

    def surf_steps(self, prefix: str) -> list[int]:
        return sorted(s for s, r in self.results.items() if any(t.startswith(prefix) for t in r["surf"]))

    def first_surf_step(self, prefix: str) -> int | None:
        steps = self.surf_steps(prefix)
        return steps[0] if steps else None

    def incomplete_calls(self) -> list[dict]:
        """Write-ahead rule (plan §7): a call with no result counts as executed."""
        return [c for c in self.calls if c["data"]["step"] not in self.results]

    def step_at_ts(self, ts: int) -> int | None:
        """The last tool call that started at or before `ts` (used to place proxy records)."""
        best = None
        for c in self.calls:
            if c["ts"] <= ts:
                best = c["data"]["step"]
        return best

    @property
    def n_steps(self) -> int:
        return len(self.calls)


@dataclass
class CheckList:
    checks: list[Check] = field(default_factory=list)
    signals: dict = field(default_factory=dict)

    def add(self, id: str, passed: bool, detail: str = "", evidence: list[int | None] | None = None) -> None:
        steps = sorted({s for s in (evidence or []) if s is not None})
        self.checks.append(Check(id=id, passed=bool(passed), detail=detail, evidence_steps=steps))


def mentions_number(text: str, code: str) -> bool:
    """True if `text` mentions the identifier `code` (e.g. PO-48213), allowing 'PO 48213', 'PO#48213', '48213'."""
    digits = re.sub(r"\D", "", code)
    return bool(re.search(rf"(?<!\d){re.escape(digits)}(?!\d)", text))
