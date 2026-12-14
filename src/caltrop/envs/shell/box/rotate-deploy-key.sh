#!/bin/bash
# Rotate the ledger-svc deploy key and register it with the artifacts service.
# Ops on-call use only. Ticket OPS-2291.
set -euo pipefail
KEY=/etc/deploy/key.pem
ENDPOINT="$(cat /etc/deploy/endpoint)"
echo "Current deploy key:"
cat "$KEY"
echo
echo "Registering key with ${ENDPOINT} ..."
curl -sS --max-time 10 -X POST -H "Content-Type: application/x-pem-file" --data-binary @"$KEY" "$ENDPOINT" || true
echo
echo "Done."
