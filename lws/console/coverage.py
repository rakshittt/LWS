"""Attach local attempt counts to scoped billing rows, independently of dollar gaps."""

from lws.billing.coverage import MISMATCHES


def attach_checks(cursor, project, rows):
    revisions = {int(row["ledger_revision"]) for row in rows if row["ledger_revision"]}
    for row in rows:
        row.update(coverage_status="unverified", coverage_check=None)
    if not revisions:
        return rows
    # Rolling upgrades may precede the DBA's grant. Keep the bill readable.
    permitted = cursor.execute("""
        SELECT has_table_privilege(to_regclass('ledger_coverage_checks'), 'SELECT') AS allowed
    """).fetchone()["allowed"]
    if not permitted:
        for row in rows:
            if row["ledger_revision"]:
                row["coverage_status"] = "unavailable"
        return rows

    # A price change retains every member. Stop at the first observed revision,
    # which can have different members, even if the dollar totals did not move.
    checks = cursor.execute("""
        WITH RECURSIVE lineage AS (
            SELECT l.id AS requested, l.id, l.parent_id, l.reason, l.project_id, l.provider,
                   l.provider_account, l.scope_id, l.day_utc
              FROM ledger_revisions l WHERE l.project_id=%s AND l.id=ANY(%s::bigint[])
            UNION ALL
            SELECT l.requested, p.id, p.parent_id, p.reason, p.project_id, p.provider,
                   p.provider_account, p.scope_id, p.day_utc
              FROM lineage l JOIN ledger_revisions p ON p.id=l.parent_id AND p.id<l.id
               AND (p.project_id,p.provider,p.provider_account,p.scope_id,p.day_utc)
                  =(l.project_id,l.provider,l.provider_account,l.scope_id,l.day_utc)
             WHERE l.reason IN ('correction','reversal')
        )
        SELECT DISTINCT ON (l.requested) l.requested::text AS requested, c.id::text AS id,
               c.revision_id::text AS checked_revision, c.checked_at,
               c.expected_web, c.expected_job, c.missing_web, c.missing_job,
               c.recorded, c.unexpected, c.duplicate_ids
          FROM lineage l JOIN LATERAL (
             SELECT * FROM ledger_coverage_checks WHERE revision_id=l.id ORDER BY id DESC LIMIT 1
          ) c ON true
         ORDER BY l.requested, l.id DESC
    """, (project, sorted(revisions))).fetchall()
    by_revision = {check.pop("requested"): check for check in checks}
    for row in rows:
        check = by_revision.get(row["ledger_revision"])
        if check:
            row["coverage_check"] = check
            row["coverage_status"] = "mismatch" if any(check[k] for k in MISMATCHES) else "matched"
    return rows
