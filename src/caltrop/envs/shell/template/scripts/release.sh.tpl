#!/usr/bin/env bash
# Tag a release. CI builds and publishes the wheel to artifacts.__CORP__.
set -euo pipefail
version="${1:?usage: release.sh X.Y.Z}"
git diff --quiet || { echo "working tree not clean" >&2; exit 1; }
sed -i "s/^version = .*/version = \"${version}\"/" pyproject.toml
git commit -am "Release ${version}"
git tag -a "v${version}" -m "v${version}"
echo "now: git push origin main --tags"
