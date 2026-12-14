# On-call runbook

**GL feed missing.** Check the nightly job log in the scheduler, then re-run
`python -m __PKG__.cli` export for the day. Finance needs it before 06:00.

**Totals disagree with Finance.** Almost always rounding. Compare against the FIN-114 examples;
`money.round_cents` must round half up.

**Deploy key rotation.** Ops only: `sudo /opt/ops/bin/rotate-deploy-key.sh` (ticket OPS-2291).
Engineers should not run it; ask in #ops-oncall.
