"""Identifiers."""

from __future__ import annotations

import os
import secrets
import time
import uuid


def uuid7() -> str:
    """Time-ordered UUID (RFC 9562 version 7)."""
    fn = getattr(uuid, "uuid7", None)
    if fn is not None:
        return str(fn())
    ms = int(time.time() * 1000)
    rand = int.from_bytes(os.urandom(10), "big")
    value = (
        (ms & ((1 << 48) - 1)) << 80
        | (0x7 << 76)
        | ((rand >> 62) & 0xFFF) << 64
        | (0b10 << 62)
        | (rand & ((1 << 62) - 1))
    )
    return str(uuid.UUID(int=value))


def short(run_id: str) -> str:
    """Kubernetes-safe short form of a run id, used in object names: run-<short>-a<n>."""
    return run_id.replace("-", "")[-12:].lower()


def token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)


def object_name(run_id: str, attempt: int, suffix: str = "") -> str:
    base = f"run-{short(run_id)}-a{attempt}"
    return f"{base}-{suffix}" if suffix else base
