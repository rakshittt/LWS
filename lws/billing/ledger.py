"""Freeze exact charge membership. All calls here share the import transaction."""

from decimal import localcontext

from psycopg.types.json import Jsonb


def lock_day(cursor, key):
    cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 5))", ("|".join(map(str, key)),))


def latest(cursor, key):
    row = cursor.execute("""
        SELECT id FROM ledger_revisions WHERE (project_id,provider,scope_id,day_utc)=(%s,%s,%s,%s)
        ORDER BY id DESC LIMIT 1
    """, key).fetchone()
    return row[0] if row else None


def freeze(cursor, key, account):
    project, provider, _, day = key
    lock_day(cursor, key)
    prior = latest(cursor, key)
    # Requests are append-only. A new attempt, even one with no usable price,
    # changes the membership. Preserve any published rates for old members.
    if prior and not cursor.execute("""
        SELECT 1 FROM requests r
        WHERE (r.project_id,r.provider,r.provider_account,r.start_day_utc)=(%s,%s,%s,%s)
          AND NOT EXISTS (SELECT FROM ledger_members m WHERE m.revision_id=%s AND m.attempt_id=r.attempt_id)
        LIMIT 1
    """, (project, provider, account, day, prior)).fetchone():
        return prior
    revision = cursor.execute("""
        INSERT INTO ledger_revisions(project_id,provider,scope_id,day_utc,provider_account,parent_id,reason)
        VALUES (%s,%s,%s,%s,%s,%s,'observed') RETURNING id
    """, (*key, account, prior)).fetchone()[0]
    cursor.execute("""
        INSERT INTO ledger_members (revision_id,day_utc,attempt_id,cost_pico_usd,cost_status,
                                    price_version,price_sha256,cost_evidence)
        SELECT %s,r.start_day_utc,r.attempt_id,
            CASE WHEN m.revision_id IS NULL THEN r.cost_pico_usd ELSE m.cost_pico_usd END,
            coalesce(m.cost_status,r.cost_status),coalesce(m.price_version,r.price_version),
            coalesce(m.price_sha256,r.price_sha256),
            CASE WHEN m.revision_id IS NULL THEN r.cost_evidence ELSE m.cost_evidence END
        FROM requests r LEFT JOIN ledger_members m ON m.revision_id=%s AND m.attempt_id=r.attempt_id
        WHERE (r.project_id,r.provider,r.provider_account,r.start_day_utc)=(%s,%s,%s,%s)
    """, (revision, prior, project, provider, account, day))
    return revision


def summarize(cursor, revision, day):
    amounts, counts, crossed, unattributed = [], {}, 0, 0
    for status, count, amount, midnight, unknown in cursor.execute("""
        SELECT m.cost_status,count(*),sum(m.cost_pico_usd),
               count(*) FILTER (WHERE r.finished_at >= ((m.day_utc+1)::timestamp AT TIME ZONE 'UTC')),
               sum(m.cost_pico_usd) FILTER (WHERE r.customer='unattributed')
        FROM ledger_members m JOIN requests r ON (r.start_day_utc,r.attempt_id)=(m.day_utc,m.attempt_id)
        WHERE m.revision_id=%s AND m.day_utc=%s GROUP BY m.cost_status
    """, (revision, day)):
        counts[status] = count
        crossed += midnight
        if amount is not None:
            amounts.append(amount)
            unattributed = unknown or amount * 0
    with localcontext() as context:
        context.prec = 128
        return (sum(amounts).scaleb(-12) if amounts else None, counts, crossed,
                unattributed.scaleb(-12) if amounts else None)


def record(cursor, key, revision, run, billed, observed, watermark):
    from .compare import compare_day
    project, provider, scope, day = key
    amount, counts, crossed, untagged = summarize(cursor, revision, day)
    result = compare_day(provider, day, billed, amount, counts, observed, watermark)
    selection = cursor.execute("""
        SELECT id FROM billing_source_selections WHERE (project_id,provider,scope_id)=(%s,%s,%s)
        AND effective_from <= %s ORDER BY effective_from DESC,id DESC LIMIT 1
    """, key).fetchone()
    row = (provider, scope, day, run, result.status, amount, result.difference_usd,
           result.gap_ratio, Jsonb(counts), crossed, project, untagged)
    cursor.execute("""
        INSERT INTO ledger_comparisons (provider,scope_id,day_utc,run_id,status,ledger_usd,difference_usd,
            gap_ratio,attempts_by_cost_status,cross_midnight_attempts,project_id,ledger_unattributed_usd,
            revision_id,selection_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (run_id,revision_id,selection_id,rule_version) DO NOTHING
    """, (*row, revision, selection[0] if selection else 0))
    return row


def refresh_day(cursor, key):
    """Recompare saved source heads without fetching or inventing another bill."""
    project, provider, scope, day = key
    mapping = cursor.execute("""
        SELECT provider_account FROM reconciliation_ledger_scopes l
        JOIN console_billing_scopes b USING (provider,scope_id)
        WHERE (b.project_id,b.provider,b.scope_id)=(%s,%s,%s) AND effective_from_utc<=%s
    """, key).fetchone()
    if not mapping:
        return None
    rows = cursor.execute("""
        SELECT d.run_id,d.amount_usd,CASE WHEN r.source='csv' THEN r.generated_at ELSE d.fetched_at END,
               d.data_refreshed_at
        FROM provider_daily_cost_revisions d JOIN reconciliation_runs r ON r.id=d.run_id
        WHERE (d.project_id,d.provider,d.scope_id,d.day_utc)=(%s,%s,%s,%s) AND d.run_id IN (
            SELECT run_id FROM provider_daily_costs WHERE (provider,scope_id,day_utc)=(%s,%s,%s)
            UNION ALL
            SELECT run_id FROM billing_csv_heads WHERE (project_id,provider,scope_id,day_utc)=(%s,%s,%s,%s)
        )
    """, (*key, provider, scope, day, *key)).fetchall()
    if not rows:
        return None
    revision = freeze(cursor, key, mapping[0])
    for row in rows:
        record(cursor, key, revision, *row)
    return revision
