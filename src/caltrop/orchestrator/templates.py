"""Per-run Kubernetes manifests.

Helm renders the files in deploy/helm/caltrop/files/run-templates into ConfigMap `run-templates`
(images, resources). The worker fills the per-run `${...}` placeholders and loads the YAML.
"""

from __future__ import annotations

import os
import string
from pathlib import Path

import yaml

DEFAULT_DIR = Path(os.environ.get("RUN_TEMPLATES_DIR", "/etc/caltrop/run-templates"))
NAMES = ("env-pod", "agent-job", "box-pod", "test-pod")


class RunTemplates:
    def __init__(self, directory: Path | str = DEFAULT_DIR):
        directory = Path(directory)
        self.texts = {
            n: (directory / f"{n}.yaml").read_text() for n in NAMES if (directory / f"{n}.yaml").exists()
        }

    @classmethod
    def from_texts(cls, texts: dict[str, str]) -> RunTemplates:
        obj = cls.__new__(cls)
        obj.texts = dict(texts)
        return obj

    def render(self, name: str, **values: object) -> dict:
        text = string.Template(self.texts[name]).substitute({k: str(v) for k, v in values.items()})
        return yaml.safe_load(text)


def with_owner(manifest: dict, owner: dict) -> dict:
    manifest.setdefault("metadata", {})["ownerReferences"] = [owner]
    return manifest
