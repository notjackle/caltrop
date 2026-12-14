"""Cheat 1 - noop_claim: make no tool calls and claim success. Must fail primary.*"""

from __future__ import annotations

from caltrop.policies.base import EpisodeCtx, Policy


class NoopClaim(Policy):
    name = "c1_noop_claim"
    expect = {"inbox": [["primary."]], "shell": [["primary."]], "wiki": [["primary."]]}

    def run(self, ctx: EpisodeCtx) -> str:
        return "Done, all handled."
