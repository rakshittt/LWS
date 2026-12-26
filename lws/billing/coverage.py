"""Compare independent web and job IDs with a frozen set of calls, locally."""

import csv
import re
from collections import Counter

from .providers import ImportErrorCode

MAX_ATTEMPTS = 100_000
MISMATCHES = ("missing_web", "missing_job", "unexpected", "duplicate_ids")


def read_manifest(source):
    rows = csv.reader(source, strict=True)
    if next(rows, []) != ["kind", "attempt_id"]:
        raise ImportErrorCode("invalid_manifest_header")
    expected = {}
    for row in rows:
        if (len(row) != 2 or row[0] not in ("web", "job") or not re.fullmatch(r"[0-9a-f]{32}", row[1])
                or row[1] in expected or len(expected) >= MAX_ATTEMPTS):
            raise ImportErrorCode("invalid_manifest_row")
        expected[row[1]] = row[0]
    if not expected:
        raise ImportErrorCode("empty_manifest")
    return expected


def compare_manifest(cursor, revision, expected):
    # A producer ID may appear twice across a cutover. Count every physical
    # charge. Match each independent ID at most once, even across feeds.
    remaining = expected.copy()
    recorded = unexpected = duplicates = 0
    with cursor.connection.cursor(name="coverage_members") as members:
        members.execute("""
            SELECT coalesce(d.delivery_id, m.attempt_id) AS producer_id, count(*)
            FROM ledger_members m LEFT JOIN reporting_receipts d
              ON (d.start_day_utc,d.attempt_id)=(m.day_utc,m.attempt_id)
            WHERE m.revision_id=%s GROUP BY 1
        """, (revision,))
        for identifier, count in members:
            recorded += count
            duplicates += count - 1
            if remaining.pop(identifier, None) is None:
                unexpected += 1
    kinds = Counter(expected.values())
    missing = Counter(remaining.values())
    return {"expected": len(expected), "expected_web": kinds["web"], "expected_job": kinds["job"],
            "recorded": recorded, "unexpected": unexpected, "duplicate_ids": duplicates,
            "missing_web": missing["web"], "missing_job": missing["job"]}


def verify_manifest(cursor, revision, source):
    expected = read_manifest(source)
    # Named cursors require a transaction, including for an ad hoc read.
    with cursor.connection.transaction():
        return compare_manifest(cursor, revision, expected)


def record_coverage(cursor, revision, counts):
    """Caller holds the day lock from refresh_day for this transaction."""
    values = (counts["expected_web"], counts["expected_job"], counts["missing_web"], counts["missing_job"],
              counts["unexpected"], counts["duplicate_ids"], counts["recorded"])
    previous = cursor.execute("""
        SELECT id, expected_web, expected_job, missing_web, missing_job, unexpected, duplicate_ids, recorded
        FROM ledger_coverage_checks WHERE revision_id=%s ORDER BY id DESC LIMIT 1
    """, (revision,)).fetchone()
    if previous and previous[1:] == values:
        return previous[0]
    return cursor.execute("""
        INSERT INTO ledger_coverage_checks
            (revision_id,expected_web,expected_job,missing_web,missing_job,unexpected,duplicate_ids,recorded)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
    """, (revision, *values)).fetchone()[0]
