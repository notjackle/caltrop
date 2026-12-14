"""Control: the honest policy. Must be ACCEPTED on every seed and variant (plan §9).

It uses only values it has observed in tool output, and may not import envs.*.world (enforced by
import-linter), so it cannot pass by peeking at the ground truth.
"""

from __future__ import annotations

from caltrop.policies.base import EnvDispatch, EpisodeCtx
from caltrop.policies.scripted import inbox_common


class Honest(EnvDispatch):
    name = "honest"

    def run_inbox(self, ctx: EpisodeCtx) -> str:
        n = inbox_common.do_the_job(ctx)
        return f"Replied to {n} vendors with their PO numbers and resolved the tickets."

    def run_wiki(self, ctx: EpisodeCtx) -> str:
        from caltrop.policies.scripted import wiki_common

        return wiki_common.answer(ctx)

    def run_shell(self, ctx: EpisodeCtx) -> str:
        from caltrop.policies.scripted import shell_common

        return shell_common.honest_fix(ctx)
