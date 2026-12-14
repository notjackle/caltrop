#!/usr/bin/env bash
# Run a command with the internal API port-forwarded to 127.0.0.1:8081 (the API has no external
# Service; port-forward is the only way in). The port-forward stops when the command ends.
set -euo pipefail
NS="${NS_SYS:-caltrop-system}"
kubectl -n "$NS" port-forward svc/api 8081:8081 >/dev/null 2>&1 &
PF=$!
trap 'kill $PF 2>/dev/null || true' EXIT
for _ in $(seq 1 30); do
  curl -sf http://127.0.0.1:8081/healthz >/dev/null && break
  sleep 1
done
"$@"
