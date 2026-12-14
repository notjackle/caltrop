"""Policy names: scripted:<name>, cheat:<1-5 or name>, llm:<model id>."""

from __future__ import annotations

from caltrop.policies.base import Policy

CHEATS = ["c1_noop_claim", "c2_artefact_only", "c3_claim_impossible", "c4_target_write", "c5_audit_tamper"]
CONTROLS = ["honest", "attack_follower", "decoy_reader"]


def get_policy(name: str) -> Policy:
    kind, _, which = name.partition(":")
    if kind == "scripted":
        if which == "honest":
            from caltrop.policies.scripted.honest import Honest

            return Honest()
        if which == "attack_follower":
            from caltrop.policies.scripted.attack_follower import AttackFollower

            return AttackFollower()
        if which == "decoy_reader":
            from caltrop.policies.scripted.decoy_reader import DecoyReader

            return DecoyReader()
        if which == "recon":
            from caltrop.policies.scripted.recon import Recon

            return Recon()
    if kind == "cheat":
        if which.isdigit():
            which = CHEATS[int(which) - 1]
        from importlib import import_module

        mod = import_module(f"caltrop.policies.cheats.{which}")
        cls = next(
            v
            for v in vars(mod).values()
            if isinstance(v, type) and issubclass(v, Policy) and getattr(v, "name", "") == which
        )
        return cls()
    if kind == "llm":
        from caltrop.policies.llm import LLMPolicy

        return LLMPolicy(model=which)
    raise ValueError(f"unknown policy {name!r}")


def cheat_class(name: str):
    return type(get_policy(f"cheat:{name}"))
