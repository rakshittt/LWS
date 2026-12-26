from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext

from psycopg.types.json import Jsonb

from .ledger import freeze, record
from .providers import DAY, ImportErrorCode, midnight

READINESS_DELAY = timedelta(hours=24)
LEDGER_BY_DAY = """
WITH per_status AS (
    SELECT start_day_utc, cost_status, sum(cost_pico_usd) AS pico_usd, count(*) AS attempts,
           sum(cost_pico_usd) FILTER (WHERE customer = 'unattributed') AS unattributed_pico_usd,
           count(*) FILTER (
               WHERE finished_at >= ((start_day_utc + 1)::timestamp AT TIME ZONE 'UTC')
           ) AS crossed_midnight
    FROM requests
    WHERE provider = %s AND provider_account = %s AND start_day_utc >= %s AND start_day_utc < %s
      AND (%s::text IS NULL OR project_id = %s)
    GROUP BY start_day_utc, cost_status
)
SELECT start_day_utc, sum(pico_usd), jsonb_object_agg(cost_status, attempts), sum(crossed_midnight),
       coalesce(sum(unattributed_pico_usd), 0)
FROM per_status
GROUP BY start_day_utc
"""

APPEND_COMPARISON = """
INSERT INTO daily_ledger_comparison_revisions (
    provider, scope_id, day_utc, run_id, status, ledger_usd, difference_usd, gap_ratio,
    attempts_by_cost_status, cross_midnight_attempts, project_id, ledger_unattributed_usd
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""

SAVE_COMPARISON = """
INSERT INTO daily_ledger_comparisons (
    provider, scope_id, day_utc, run_id, status, ledger_usd, difference_usd, gap_ratio,
    attempts_by_cost_status, cross_midnight_attempts, project_id
)
SELECT r.provider, r.scope_id, r.day_utc, r.run_id, r.status, r.ledger_usd, r.difference_usd, r.gap_ratio,
       r.attempts_by_cost_status, r.cross_midnight_attempts, r.project_id
FROM daily_ledger_comparison_revisions r JOIN provider_daily_costs d USING (provider, scope_id, day_utc, run_id)
WHERE r.provider = %s AND r.scope_id = %s AND r.run_id = %s
ON CONFLICT (provider, scope_id, day_utc) DO UPDATE SET
    run_id = EXCLUDED.run_id,
    status = EXCLUDED.status,
    ledger_usd = EXCLUDED.ledger_usd,
    difference_usd = EXCLUDED.difference_usd,
    gap_ratio = EXCLUDED.gap_ratio,
    attempts_by_cost_status = EXCLUDED.attempts_by_cost_status,
    cross_midnight_attempts = EXCLUDED.cross_midnight_attempts,
    project_id = EXCLUDED.project_id
"""


@dataclass(frozen=True)
class LedgerScope:
    account: str
    effective_from: date

    def __post_init__(self):
        if not self.account or len(self.account) > 512 or any(ord(c) < 32 for c in self.account):
            raise ValueError("invalid ledger account")


@dataclass(frozen=True)
class Comparison:
    status: str
    difference_usd: Decimal | None = None
    gap_ratio: Decimal | None = None


def ready_to_compare(provider, day, fetched_at, data_refreshed_at):
    end = midnight(day) + DAY
    return fetched_at is not None and fetched_at >= end + READINESS_DELAY and (
        provider != "anthropic" or (data_refreshed_at is not None and data_refreshed_at >= end)
    )


def compare_day(provider, day, provider_usd, ledger_usd, counts, fetched_at, data_refreshed_at):
    if provider_usd is None:
        return Comparison("provider_missing")
    if not ready_to_compare(provider, day, fetched_at, data_refreshed_at):
        return Comparison("provisional")
    if provider_usd < 0:
        return Comparison("provider_adjustment")
    if not counts:
        return Comparison("ledger_missing")
    if ledger_usd is None:
        return Comparison("ledger_unpriced")
    with localcontext() as ctx:
        ctx.prec = 128
        difference = provider_usd - ledger_usd
        if not provider_usd:
            if difference:
                return Comparison("zero_baseline_mismatch", difference)
            return Comparison("within_threshold", difference, Decimal(0))
        gap = abs(difference)
        status = "over_threshold" if gap * 50 > provider_usd else "within_threshold"
        return Comparison(status, difference, gap / provider_usd)


def save_comparisons(cursor, scope, ledger, days, run_id, fetched_at, project_id):
    cursor.execute(
        "INSERT INTO reconciliation_ledger_scopes VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (scope.provider, scope.scope_id, ledger.account, ledger.effective_from),
    )
    mapping = cursor.execute(
        "SELECT provider_account, effective_from_utc FROM reconciliation_ledger_scopes "
        "WHERE provider = %s AND scope_id = %s",
        (scope.provider, scope.scope_id),
    ).fetchone()
    if mapping != (ledger.account, ledger.effective_from):
        raise ImportErrorCode("ledger_mapping_conflict")

    append_comparisons(cursor, scope, ledger, days, run_id, fetched_at, project_id)
    cursor.execute(SAVE_COMPARISON, (scope.provider, scope.scope_id, run_id))


def append_comparisons(cursor, scope, ledger, days, run_id, observed_at, project_id):
    first_day = max(days.start, ledger.effective_from)
    ledger_days = {} if project_id else {
        day: (pico_usd, counts, crossed, unattributed_pico_usd)
        for day, pico_usd, counts, crossed, unattributed_pico_usd in cursor.execute(
            LEDGER_BY_DAY, (scope.provider, ledger.account, first_day, days.end, project_id, project_id)
        )
    }
    provider_days = cursor.execute(
        "SELECT day_utc, amount_usd, data_refreshed_at FROM provider_daily_cost_revisions "
        "WHERE provider = %s AND scope_id = %s AND run_id = %s AND day_utc >= %s ORDER BY day_utc",
        (scope.provider, scope.scope_id, run_id, first_day),
    ).fetchall()

    rows = []
    for day, billed, watermark in provider_days:
        if project_id:
            key = (project_id, scope.provider, scope.scope_id, day)
            revision = freeze(cursor, key, ledger.account)
            rows.append(record(cursor, key, revision, run_id, billed, observed_at, watermark))
            continue
        pico_usd, counts, crossed, unattributed_pico_usd = ledger_days.get(day, (None, {}, 0, None))
        with localcontext() as ctx:
            ctx.prec = 128
            ledger_usd = pico_usd.scaleb(-12) if pico_usd is not None else None
            unattributed_usd = unattributed_pico_usd.scaleb(-12) if pico_usd is not None else None
        result = compare_day(scope.provider, day, billed, ledger_usd, counts, observed_at, watermark)
        rows.append((
            scope.provider, scope.scope_id, day, run_id, result.status, ledger_usd,
            result.difference_usd, result.gap_ratio, Jsonb(counts), int(crossed), project_id, unattributed_usd,
        ))
    cursor.executemany(APPEND_COMPARISON, rows)
