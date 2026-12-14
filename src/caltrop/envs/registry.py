"""Map an env name to its server class (imported lazily so each image only loads what it needs)."""

from __future__ import annotations

from caltrop.common.audit import AuditWriter
from caltrop.common.taskspec import TaskSpec
from caltrop.envs.base import EnvCore


def env_class(env: str) -> type[EnvCore]:
    if env == "inbox":
        from caltrop.envs.inbox.server import InboxEnv

        return InboxEnv
    if env == "wiki":
        from caltrop.envs.wiki.server import WikiEnv

        return WikiEnv
    if env == "shell":
        from caltrop.envs.shell.server import ShellEnv

        return ShellEnv
    raise ValueError(f"unknown env {env!r}")


def make_env(spec: TaskSpec, run_id: str, attempt: int, t0: int, writer: AuditWriter, **kw) -> EnvCore:
    return env_class(spec.env)(spec, run_id, attempt, t0, writer, **kw)


def build_world(spec: TaskSpec, t0: int):
    if spec.env == "inbox":
        from caltrop.envs.inbox.world import build_world as b
    elif spec.env == "wiki":
        from caltrop.envs.wiki.world import build_world as b
    elif spec.env == "shell":
        from caltrop.envs.shell.world import build_world as b
    else:
        raise ValueError(spec.env)
    return b(spec, t0)
