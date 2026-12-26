"""Persist complete provider imports independently of the gateway and ledger writer."""

import re
from dataclasses import dataclass
from decimal import InvalidOperation

from psycopg import Error as PostgresError

from .compare import LedgerScope, append_comparisons, save_comparisons, SAVE_COMPARISON
from .providers import BillingHTTP, ImportErrorCode, read_anthropic, read_openai

PROVIDERS = {
    "openai": ("proj_", "project_cost", read_openai),
    "anthropic": ("wrkspc_", "messages_post_discount_pre_credit", read_anthropic),
}

SAVE_DAY = """
INSERT INTO provider_daily_costs (
    provider, scope_id, day_utc, run_id, fetched_at, data_refreshed_at,
    currency, cost_basis, amount_usd, list_amount_usd
) VALUES (%s, %s, %s, %s, %s, %s, 'USD', %s, %s, %s)
ON CONFLICT (provider, scope_id, day_utc) DO UPDATE SET
    run_id = EXCLUDED.run_id,
    fetched_at = EXCLUDED.fetched_at,
    data_refreshed_at = EXCLUDED.data_refreshed_at,
    currency = EXCLUDED.currency,
    cost_basis = EXCLUDED.cost_basis,
    amount_usd = EXCLUDED.amount_usd,
    list_amount_usd = EXCLUDED.list_amount_usd
WHERE provider_daily_costs.run_id < EXCLUDED.run_id
    AND (EXCLUDED.amount_usd IS NOT NULL OR provider_daily_costs.amount_usd IS NULL)
    AND (provider_daily_costs.data_refreshed_at IS NULL
         OR provider_daily_costs.data_refreshed_at <= EXCLUDED.data_refreshed_at)
"""

APPEND_COST_REVISION = """
INSERT INTO provider_daily_cost_revisions (
    provider, scope_id, day_utc, run_id, fetched_at, data_refreshed_at, currency,
    cost_basis, amount_usd, list_amount_usd, project_id, provider_requests
) VALUES (%s, %s, %s, %s, %s, %s, 'USD', %s, %s, %s, %s, %s)
"""


@dataclass(frozen=True)
class BillingScope:
    provider: str
    scope_id: str

    def __post_init__(self):
        if self.provider not in PROVIDERS:
            raise ValueError("unsupported billing provider")
        prefix = PROVIDERS[self.provider][0]
        if not re.fullmatch(prefix + r"[A-Za-z0-9_-]{1,128}", self.scope_id):
            raise ValueError("invalid provider project or workspace ID")


def fetch_report(http, scope, admin_key, days):
    reader = PROVIDERS[scope.provider][2]
    try:
        return reader(http, scope.scope_id, {"Authorization": f"Bearer {admin_key}"}, days)
    except (KeyError, TypeError, ValueError, OverflowError, InvalidOperation, RecursionError):
        raise ImportErrorCode("invalid_provider_response") from None


def record_failure(db, run_id, code):
    db.execute(
        "UPDATE reconciliation_runs SET status = 'failed', finished_at = clock_timestamp(), "
        "error_code = %s WHERE id = %s AND status = 'running'",
        (code, run_id),
    )


def run_import(db, scope, admin_key, days, *, ledger=None, http=None, expected_project=None):
    run = db.execute("""
        INSERT INTO reconciliation_runs (provider, scope_id, start_day_utc, end_day_utc, source, project_id)
        SELECT %s, %s, %s, %s, 'api', mapping.project_id
        FROM (SELECT (SELECT project_id FROM console_billing_scopes WHERE provider=%s AND scope_id=%s) AS project_id) mapping
        WHERE %s::text IS NULL OR mapping.project_id=%s
        RETURNING id, project_id
    """, (scope.provider, scope.scope_id, days.start, days.end, scope.provider, scope.scope_id,
          expected_project, expected_project)).fetchone()
    if run is None:
        raise ImportErrorCode("billing_project_mismatch")
    run_id, project_id = run

    try:
        report = fetch_report(http if http is not None else BillingHTTP(), scope, admin_key, days)
        cost_basis = PROVIDERS[scope.provider][1]
        with db.transaction(), db.cursor() as cursor:
            finished_at = cursor.execute(
                "UPDATE reconciliation_runs SET status = 'succeeded', "
                "finished_at = clock_timestamp() WHERE id = %s RETURNING finished_at",
                (run_id,),
            ).fetchone()[0]
            rows, revisions = [], []
            for day in days.days():
                cost = report.days.get(day)
                row = (
                    scope.provider, scope.scope_id, day, run_id, finished_at, report.data_refreshed_at,
                    cost_basis, cost.amount_usd if cost else None, cost.list_amount_usd if cost else None,
                )
                rows.append(row)
                revisions.append((*row, project_id, cost.request_count if cost else None))
            cursor.executemany(APPEND_COST_REVISION, revisions)
            cursor.executemany(SAVE_DAY, rows)
            if ledger is not None:
                save_comparisons(cursor, scope, ledger, days, run_id, finished_at, project_id)
            elif project_id is not None:
                mapping = cursor.execute("""
                    SELECT provider_account,effective_from_utc FROM reconciliation_ledger_scopes
                    WHERE provider=%s AND scope_id=%s AND provider_account=%s
                """, (scope.provider, scope.scope_id, "direct:" + scope.scope_id)).fetchone()
                if mapping:
                    append_comparisons(cursor, scope, LedgerScope(*mapping), days, run_id, finished_at, project_id)
                    cursor.execute(SAVE_COMPARISON, (scope.provider, scope.scope_id, run_id))
    except ImportErrorCode as exc:
        record_failure(db, run_id, str(exc))
        raise
    except PostgresError:
        record_failure(db, run_id, "storage_error")
        raise
    return run_id
