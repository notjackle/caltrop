"""`python -m __PKG__.cli totals invoice.json` and friends (used by finance ops)."""

from __future__ import annotations

import argparse
import json
import sys

from __PKG__.invoices import InvoiceError, compute_totals


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="__PKG__")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("totals", help="print the totals of an invoice JSON file")
    t.add_argument("path")
    args = p.parse_args(argv)
    if args.cmd == "totals":
        with open(args.path) as f:
            doc = json.load(f)
        try:
            totals = compute_totals(doc["lines"], doc.get("tax_rate", "0"), doc.get("discount_pct", "0"))
        except (InvoiceError, KeyError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        print(json.dumps(totals.as_dict(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
