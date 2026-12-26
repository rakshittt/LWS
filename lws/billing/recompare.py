"""Recompute a saved day's membership after late delivery, without another API request."""

import argparse
import os
import csv
import json
from datetime import date

from psycopg import Error

from lws.db import connect
from .coverage import MISMATCHES, compare_manifest, read_manifest, record_coverage
from .providers import ImportErrorCode
from .ledger import refresh_day
from .worker import BillingScope


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("provider", choices=("openai", "anthropic"))
    parser.add_argument("scope")
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("--manifest", type=argparse.FileType("r", encoding="utf-8"))
    parser.add_argument("--record-coverage", action="store_true",
                        help="save only coverage counts for Finance on this ledger revision")
    args = parser.parse_args()
    if args.record_coverage and not args.manifest:
        parser.error("--record-coverage requires --manifest")
    check_id = None
    try:
        expected = None
        if args.manifest:
            with args.manifest:
                expected = read_manifest(args.manifest)
        BillingScope(args.provider, args.scope)
        with connect(os.environ["DATABASE_URL"]) as db, db.transaction(), db.cursor() as cursor:
            revision = refresh_day(cursor, (args.project, args.provider, args.scope, args.day))
            coverage = compare_manifest(cursor, revision, expected) if expected and revision else None
            if coverage and args.record_coverage:
                check_id = record_coverage(cursor, revision, coverage)
    except (csv.Error, ImportErrorCode, UnicodeError, OSError):
        parser.error("Invalid local manifest. Use kind,attempt_id and unique web or job IDs.")
    except (Error, KeyError, ValueError):
        parser.error("Check the local database configuration, scope and grants")
    if not revision:
        parser.error("No mapped full day with saved billing evidence")
    print(json.dumps({"ledger_revision": revision, "coverage": coverage or "unverified", "coverage_check_id": check_id}))
    if coverage and any(coverage[key] for key in MISMATCHES):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
