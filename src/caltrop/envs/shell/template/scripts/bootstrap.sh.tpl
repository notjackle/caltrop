#!/usr/bin/env bash
# Set up a local dev environment.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m venv .venv
.venv/bin/pip install -q -e '.[dev]'
echo "ok: run 'make test'"
