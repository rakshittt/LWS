"""Local LWS daily-cost CSV v1. Raw provider exports must be mapped on site."""

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
from hashlib import sha256

from .compare import LedgerScope, append_comparisons, ready_to_compare
from .providers import DAY, DaySlice, ImportErrorCode, midnight, utc_timestamp
from .worker import APPEND_COST_REVISION, PROVIDERS, BillingScope

MAX_BYTES = 64 * 1024
HEADER = ("provider", "scope_id", "start_utc", "end_utc", "currency", "cost_basis",
          "amount_usd", "generated_at", "data_refreshed_at")
USD = re.compile(r"-?(?:0|[1-9][0-9]{0,31})(?:\.[0-9]{1,64})?")


@dataclass(frozen=True)
class CostFile:
    scope: BillingScope
    window: DaySlice
    amounts: tuple[Decimal, ...]
    generated: datetime | None
    refreshed: datetime | None
    fingerprint: str

    def summary(self):
        with localcontext() as context:
            context.prec = 128
            total = sum(self.amounts)
        return {
            "provider": self.scope.provider, "scope_id": self.scope.scope_id,
            "start": self.window.start, "end": self.window.end, "total_usd": total,
            "cost_basis": PROVIDERS[self.scope.provider][1], "currency": "USD",
            "generated_at": self.generated, "data_refreshed_at": self.refreshed,
            "days": [
                {"day": day, "amount_usd": amount, "earliest_refresh": midnight(day) + 2 * DAY,
                 "ready": ready_to_compare(self.scope.provider, day, self.generated, self.refreshed)}
                for day, amount in zip(self.window.days(), self.amounts, strict=True)
            ],
        }


def timestamp(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        raise ImportErrorCode("expected_utc_timestamp")
    return utc_timestamp(value)


def parse_cost_file(raw, scope, now):
    if not 0 < len(raw) <= MAX_BYTES:
        raise ImportErrorCode("invalid_file_size")
    try:
        rows = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(next(rows, [])) != HEADER:
            raise ImportErrorCode("invalid_cost_header")
        amounts = []
        generated = refreshed = None
        for row in rows:
            if len(row) != len(HEADER) or len(amounts) >= 31:
                raise ImportErrorCode("invalid_rows")
            provider, identifier, start, end, currency, basis, amount, created, through = row
            if (provider, identifier) != (scope.provider, scope.scope_id):
                raise ImportErrorCode("wrong_billing_scope")
            if currency != "USD" or basis != PROVIDERS[provider][1]:
                raise ImportErrorCode("incomparable_cost_basis_or_currency")
            if not USD.fullmatch(amount):
                raise ImportErrorCode("invalid_usd_amount")
            start, end = timestamp(start), timestamp(end)
            if start != midnight(start.date()) or end != start + DAY or end > now:
                raise ImportErrorCode("expected_closed_utc_day")
            if not amounts:
                first = start
                generated = timestamp(created) if created else None
                refreshed = timestamp(through) if through else None
                if ((generated and generated > now) or (refreshed and refreshed > (generated or now))
                        or (provider == "openai" and refreshed)):
                    raise ImportErrorCode("invalid_freshness")
            if (start != first + len(amounts) * DAY or (generated and generated < end)
                    or (timestamp(created) if created else None) != generated
                    or (timestamp(through) if through else None) != refreshed):
                raise ImportErrorCode("inconsistent_window_or_freshness")
            amounts.append(Decimal(amount))
        if not amounts:
            raise ImportErrorCode("empty_cost_file")
        return CostFile(scope, DaySlice(first.date(), end.date()), tuple(amounts),
                        generated, refreshed, sha256(raw).hexdigest())
    except (UnicodeError, ValueError, csv.Error, OverflowError):
        raise ImportErrorCode("invalid_cost_file") from None


def confirm_cost_file(cursor, project, subject, report):
    """One transaction for the run, all days and any scoped ledger snapshots."""
    scope = report.scope
    key = (project, scope.provider, scope.scope_id)
    row = cursor.execute("""
        INSERT INTO reconciliation_runs (
            project_id, provider, scope_id, source, start_day_utc, end_day_utc,
            generated_at, import_fingerprint, confirmed_by, status, finished_at
        ) VALUES (%s, %s, %s, 'csv', %s, %s, %s, %s, %s, 'succeeded', clock_timestamp())
        ON CONFLICT DO NOTHING RETURNING id, finished_at
    """, (*key, report.window.start, report.window.end, report.generated, report.fingerprint, subject)).fetchone()
    if not row:
        existing = cursor.execute("""
            SELECT id FROM reconciliation_runs
            WHERE (project_id, provider, scope_id) = (%s, %s, %s)
              AND source = 'csv' AND import_fingerprint = %s
        """, (*key, report.fingerprint)).fetchone()
        return {"run_id": str(existing[0]), "duplicate": True}
    run_id, finished_at = row
    cursor.executemany(APPEND_COST_REVISION, [
        (scope.provider, scope.scope_id, day, run_id, finished_at, report.refreshed,
         PROVIDERS[scope.provider][1], amount, None, project, None)
        for day, amount in zip(report.window.days(), report.amounts, strict=True)
    ])
    mapping = cursor.execute("""
        SELECT provider_account, effective_from_utc FROM reconciliation_ledger_scopes
        WHERE provider = %s AND scope_id = %s
    """, (scope.provider, scope.scope_id)).fetchone()
    if mapping:
        append_comparisons(cursor, scope, LedgerScope(*mapping), report.window,
                           run_id, report.generated, project)
    return {"run_id": str(run_id), "duplicate": False}
