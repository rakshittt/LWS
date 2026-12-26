"""Exact ledger comparisons across two disjoint, closed UTC windows."""

import csv
from dataclasses import dataclass
from datetime import date, timedelta
from io import StringIO

from psycopg import sql

from lws.ledger.worker import USAGE_FIELDS

from .console_data import DIMENSIONS, ledger_filter
from .drivers import spend_drivers


@dataclass(frozen=True)
class Windows:
    current_start: date
    current_end: date
    previous_start: date
    previous_end: date

    @classmethod
    def build(cls, today, days, current_end, previous_end):
        current_end = current_end or today - timedelta(days=1)
        if not today - timedelta(days=366) <= current_end < today:
            raise ValueError("Choose a closed UTC window within the last 366 days")
        current_start = current_end - timedelta(days=days - 1)
        previous_end = previous_end or current_start - timedelta(days=1)
        if not today - timedelta(days=366) <= previous_end < current_start:
            raise ValueError("Choose a prior window that ends before the current window starts")
        previous_start = previous_end - timedelta(days=days - 1)
        if not today - timedelta(days=366) <= previous_start <= previous_end < current_start <= current_end < today:
            raise ValueError("Choose two nonoverlapping, closed UTC windows within the last 366 days")
        return cls(current_start, current_end, previous_start, previous_end)


def empty_totals():
    return {"cost": "0", "unattributed": "0", "requests": 0, "priced": 0, "with_usage": 0,
            **dict.fromkeys(sorted(USAGE_FIELDS), "0")}


def comparison_payload(windows, dimension, rows):
    total = {"label": None, "delta": "0", "previous": empty_totals(), "current": empty_totals()}
    groups = []
    for row in rows:
        entry = {"label": row["label"], "delta": str(row["delta"]),
                 **{name: row["windows"].get(name, empty_totals()) for name in ("previous", "current")}}
        if row["is_total"]:
            total = entry
        else:
            groups.append(entry)
    return {"windows": windows, "dimension": dimension, "total": total, "groups": groups[:100],
            "has_more_groups": len(groups) > 100}


def compare_spend(cursor, project, windows, provider, dimension, tags):
    where, arguments = ledger_filter(project, windows.previous_start, windows.current_end, provider, tags)
    usage_totals = sql.SQL(", ").join(
        sql.SQL("coalesce(sum((usage ->> {key})::numeric), 0)::text AS {column}")
        .format(key=sql.Literal(field), column=sql.Identifier(field)) for field in sorted(USAGE_FIELDS)
    )
    rows = cursor.execute(sql.SQL("""
        WITH selected AS (
            SELECT {dimension} AS label, start_day_utc >= %s AS recent, customer, cost_pico_usd, usage
            FROM accounting_requests WHERE {where} AND (start_day_utc <= %s OR start_day_utc >= %s)
        ), periods AS (
            SELECT label, grouping(label) AS is_total, recent, count(*) AS requests,
                   count(cost_pico_usd) AS priced, count(usage) AS with_usage,
                   coalesce(sum(cost_pico_usd), 0)::text AS cost,
                   coalesce(sum(cost_pico_usd) FILTER (WHERE customer = 'unattributed'), 0)::text AS unattributed,
                   {usage_totals}
            FROM selected GROUP BY GROUPING SETS ((label, recent), (recent))
        )
        SELECT label, is_total, sum(CASE WHEN recent THEN cost::numeric ELSE -cost::numeric END) AS delta,
               jsonb_object_agg(CASE WHEN recent THEN 'current' ELSE 'previous' END,
                                to_jsonb(periods) - ARRAY['label', 'is_total', 'recent']) AS windows
        FROM periods GROUP BY label, is_total
        ORDER BY is_total DESC, abs(sum(CASE WHEN recent THEN cost::numeric ELSE -cost::numeric END)) DESC, label
        LIMIT 102
    """).format(dimension=DIMENSIONS[dimension], where=where, usage_totals=usage_totals),
        (windows.current_start, *arguments, windows.previous_end, windows.current_start)).fetchall()
    result = comparison_payload(windows, dimension, rows)
    result["drivers_pico_usd"] = spend_drivers(cursor, where, arguments, windows, result["total"])
    return result


def safe_label(value):
    return "'" + value if value and value.lstrip().startswith(("=", "+", "-", "@")) else value


def comparison_csv(comparison, scope, provider, tags):
    csv_file = StringIO(newline="")
    writer = csv.writer(csv_file)
    writer.writerow(["Workspace", "Project", "Provider", "Account", "Feature", "Environment", "Model", "Group by",
                     "Group", "Window", "Start UTC", "End UTC", "Priced pico-USD", "Unattributed pico-USD",
                     "Change in pico-USD", "Requests", "Priced requests", "Requests with usage", *sorted(USAGE_FIELDS), "Ledger revision",
                     "Team", "Run", "Endpoint", "Use case"])
    dates = comparison["windows"]
    context = [scope["workspace_id"], scope["project_id"], provider, *(tags.get(key, "") for key in
               ("customer", "feature", "env", "model")), comparison["dimension"]]
    for row in [comparison["total"], *comparison["groups"]]:
        for window in ("previous", "current"):
            totals = row[window]
            writer.writerow([*(safe_label(value) for value in context), safe_label(row["label"]) or "Total", window,
                             getattr(dates, f"{window}_start"), getattr(dates, f"{window}_end"), totals["cost"],
                             totals["unattributed"], row["delta"], totals["requests"], totals["priced"], totals["with_usage"],
                             *(totals[key] for key in sorted(USAGE_FIELDS)), comparison.get("ledger_revision", ""),
                             *(safe_label(tags.get(k, "")) for k in ("team", "run_id", "endpoint", "modality"))])
    return csv_file.getvalue()
