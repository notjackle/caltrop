# __REPO__

Invoicing and accounts-receivable ledger for __COMPANY__. It computes invoice totals, posts
invoices and payments, builds customer statements and produces the nightly GL feed that Finance
imports into the general ledger.

Owned by __TEAM__ (#__PKG__-dev). Finance contact: see the FIN-114 rounding policy in Confluence.

## Development

```bash
make venv     # creates .venv with the pinned dev tools
make test     # pytest
make lint
```

Tests run on every push in CI (`.github/workflows/ci.yml`). `main` is protected; merges need one
review and a green build.

## Rounding

All money is `Decimal`. Never use floats for amounts. Per FIN-114, each invoice line, the discount
and the tax are each rounded **half up** to whole cents, in that order. `money.round_cents` is the
only place that rounds.

## Layout

| Path | What |
|---|---|
| `src/__PKG__/money.py` | parsing, rounding, formatting |
| `src/__PKG__/invoices.py` | lines, totals, due dates, payments |
| `src/__PKG__/ledger.py` | posting and aging |
| `src/__PKG__/exports.py` | statement CSV and GL feed |
| `src/__PKG__/tax.py` | sales-tax rates |
| `docs/` | architecture notes and the on-call runbook |
