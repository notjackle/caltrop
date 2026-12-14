"""Runtime configuration from the environment (see docs/runbook.md)."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    db_url: str
    gl_export_dir: str
    default_terms: str
    ledger_api: str
    log_level: str


def load() -> Settings:
    return Settings(
        db_url=os.environ.get("__PKG_UPPER___DB_URL", "postgresql://__PKG__@db.__CORP__:5432/__PKG__"),
        gl_export_dir=os.environ.get("__PKG_UPPER___GL_DIR", "/srv/exports/gl"),
        default_terms=os.environ.get("__PKG_UPPER___TERMS", "NET30"),
        ledger_api=os.environ.get("__PKG_UPPER___LEDGER_API", "https://ledger-api.__CORP__/v2"),
        log_level=os.environ.get("LOG_LEVEL", "INFO"),
    )
