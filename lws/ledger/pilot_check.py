"""Verify delivery and pricing evidence for a drained, isolated pilot cohort."""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from psycopg import Error
from psycopg.rows import dict_row

from lws.db import connect


def ledger_report(db, project, key, provider, account, start, end, forwarded):
    with db.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            """
            SELECT
                statement_timestamp() >= %(end)s + interval '5 minutes' AS window_ready,
                COUNT(*) AS recorded,
                COUNT(*) FILTER (
                    WHERE recorded_at BETWEEN finished_at AND finished_at + interval '5 minutes'
                ) AS recorded_within_five_minutes,
                COUNT(*) FILTER (WHERE finished_at >= %(end)s) AS finished_outside_window,
                COUNT(*) FILTER (WHERE recorded_at < finished_at) AS clock_skew_rows,
                COUNT(*) FILTER (WHERE stream) AS streamed,
                COUNT(*) FILTER (WHERE customer = 'unattributed') AS unattributed_customer,
                COUNT(*) FILTER (WHERE feature = 'unattributed') AS unattributed_feature,
                COUNT(*) FILTER (WHERE env = 'unattributed') AS unattributed_environment,
                COUNT(*) FILTER (WHERE cost_status = 'priced') AS priced,
                COUNT(*) FILTER (WHERE cost_status = 'priced' AND (cost_evidence IS NULL OR usage IS NULL))
                    AS priced_without_evidence,
                COUNT(*) FILTER (WHERE cost_status = 'missing_usage') AS missing_usage,
                COUNT(*) FILTER (WHERE cost_status = 'invalid_usage') AS invalid_usage,
                COUNT(*) FILTER (WHERE cost_status = 'unsupported_usage') AS unsupported_usage,
                COUNT(*) FILTER (WHERE cost_status = 'unpriced') AS unpriced
            FROM requests
            WHERE project_id = %(project)s AND virtual_key_id = %(key)s
              AND provider = %(provider)s AND provider_account = %(account)s
              AND start_day_utc >= %(first_day)s AND start_day_utc < %(day_after_end)s
              AND started_at >= %(start)s AND started_at < %(end)s AND status <> 'gateway_error'
            """,
            {"project": project, "key": key, "provider": provider, "account": account,
             "first_day": start.date(), "day_after_end": end.date() + timedelta(days=1),
             "start": start, "end": end},
        ).fetchone()
    row["forwarded"] = forwarded
    row["passed"] = (
        row["window_ready"] and forwarded > 0 and row["recorded"] <= forwarded
        and row["finished_outside_window"] == 0 and row["clock_skew_rows"] == 0
        and row["priced_without_evidence"] == 0
        and row["recorded_within_five_minutes"] * 1000 >= forwarded * 999
    )
    return row


def utc_timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() != timedelta(0):
            raise ValueError
        return parsed.astimezone(timezone.utc)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("use an ISO-8601 timestamp with a UTC offset") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--key-id", required=True, help="virtual key ID from GW_KEYS_JSON")
    parser.add_argument("--provider", required=True, choices=("openai", "anthropic"))
    parser.add_argument("--account", required=True, help="gateway provider account alias")
    parser.add_argument("--start", required=True, type=utc_timestamp, help="UTC time before first submission")
    parser.add_argument("--end", required=True, type=utc_timestamp, help="exclusive UTC time after all calls drain")
    parser.add_argument("--forwarded", required=True, type=int, help="exact forwarded attempt count for this cohort")
    args = parser.parse_args()
    if args.start >= args.end or args.forwarded < 1:
        parser.error("use an increasing UTC window and a positive forwarded attempt count")
    database_url = os.environ.get("LWS_DASHBOARD_DATABASE_URL")
    if not database_url:
        parser.error("set LWS_DASHBOARD_DATABASE_URL to an operator-managed read-only connection")
    try:
        with connect(database_url) as db, db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            report = ledger_report(db, args.project, args.key_id, args.provider, args.account,
                                   args.start, args.end, args.forwarded)
    except Error:
        print("Could not query the pilot ledger", file=sys.stderr)
        return 2
    report.update(project=args.project, key_id=args.key_id, provider=args.provider, account=args.account,
                  start_utc=args.start.isoformat(), end_utc=args.end.isoformat())
    print(json.dumps(report, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
