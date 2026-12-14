"""Runtime settings read from environment variables, with defaults for local use."""

from __future__ import annotations

import os
from dataclasses import dataclass


def env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def env_int(name: str, default: int) -> int:
    v = os.environ.get(name)
    return int(v) if v not in (None, "") else default


def env_bool(name: str, default: bool = False) -> bool:
    v = os.environ.get(name)
    if v in (None, ""):
        return default
    return v.lower() in {"1", "true", "yes", "on"}


# Run limits (plan §4): the runner stops before the Job deadline, so the two never race.
MAX_STEPS = 30
RUNNER_TIME_CAP_S = 540
JOB_DEADLINE_S = 600
MAX_ATTEMPTS = 3
LEASE_S = 90
HEARTBEAT_S = 30
REAP_EVERY_S = 15
REAP_MIN_IDLE_MS = 90_000


@dataclass(frozen=True)
class RedisSettings:
    url: str

    @classmethod
    def from_env(cls) -> RedisSettings:
        url = env_str("REDIS_URL")
        if not url:
            host = env_str("REDIS_HOST", "127.0.0.1")
            port = env_int("REDIS_PORT", 6379)
            pw = env_str("REDIS_PASSWORD")
            auth = f":{pw}@" if pw else ""
            url = f"redis://{auth}{host}:{port}/0"
        return cls(url)


def redis_client(decode: bool = True, wait_s: float = 0):
    """A Redis client. With wait_s > 0, block until Redis answers (services start before Redis)."""
    import time

    import redis

    r = redis.Redis.from_url(RedisSettings.from_env().url, decode_responses=decode)
    deadline = time.monotonic() + wait_s
    while wait_s > 0:
        try:
            r.ping()
            break
        except (redis.ConnectionError, redis.TimeoutError):
            if time.monotonic() > deadline:
                raise
            time.sleep(1)
    return r
