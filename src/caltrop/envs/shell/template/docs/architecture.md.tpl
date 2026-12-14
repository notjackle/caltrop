# Architecture

`__REPO__` is a library plus a thin CLI. The billing API (separate repo) calls it to price
invoices; the nightly job calls `exports.gl_feed` and drops the file in `/srv/exports/gl`, which
the GL importer picks up at 02:30.

```
billing-api ──> __PKG__.invoices.compute_totals ──> invoice PDF
nightly job ──> __PKG__.ledger / exports.gl_feed ──> /srv/exports/gl/*.csv ──> GL import
```

Amounts are `Decimal` end to end. Tax rates come from the finance export, refreshed quarterly.
