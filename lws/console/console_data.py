"""Read models for the local admin console. Queries use the dashboard's read-only role."""

from decimal import Decimal, localcontext
from datetime import datetime, timezone
import re

from psycopg import sql

from lws.billing.compare import ready_to_compare
from lws.ledger.worker import USAGE_FIELDS
from .modality import USE_CASE_SQL
from .coverage import attach_checks

DAILY_BASE = """
SELECT d.provider, d.scope_id, d.day_utc, d.fetched_at, d.data_refreshed_at,
       d.currency, d.amount_usd, d.list_amount_usd, d.cost_basis, d.provider_requests,
       c.id::text AS comparison_id, c.revision_id::text AS ledger_revision,
       c.ledger_usd, c.difference_usd, c.gap_ratio, c.ledger_unattributed_usd,
       c.status AS comparison_status, c.attempts_by_cost_status, c.cross_midnight_attempts,
       latest.id::text AS latest_run_id, latest.status AS latest_status, d.run_id::text AS run_id,
       observed.start_day_utc AS import_start_utc, observed.end_day_utc AS import_end_utc,
       observed.source AS billing_source, observed.generated_at, choice.primary_source,
       coalesce(head.run_id = d.run_id, false) AS is_current, head.run_id IS NULL AS primary_missing,
       api.amount_usd AS api_usd, file.amount_usd AS csv_usd, file.run_id::text AS csv_run_id,
       api.run_id::text AS api_run_id, file.generated_at AS csv_generated_at,
       file.data_refreshed_at AS csv_refreshed, api.data_refreshed_at AS api_refreshed,
       api.fetched_at AS api_fetched_at, api.cost_basis = file.cost_basis AND api.currency = file.currency
          AND api_run.source = 'api' AS same_basis
FROM provider_daily_cost_revisions d
JOIN console_billing_scopes b
  ON (b.provider, b.scope_id) = (d.provider, d.scope_id) AND (d.project_id IS NULL OR d.project_id = b.project_id)
JOIN reconciliation_runs observed ON observed.id = d.run_id
LEFT JOIN provider_daily_costs a
  ON (a.provider,a.scope_id,a.day_utc) = (d.provider,d.scope_id,d.day_utc)
LEFT JOIN provider_daily_cost_revisions api
  ON (api.provider,api.scope_id,api.day_utc,api.run_id) = (a.provider,a.scope_id,a.day_utc,a.run_id)
 AND (api.project_id IS NULL OR api.project_id = b.project_id)
LEFT JOIN reconciliation_runs api_run ON api_run.id = api.run_id
LEFT JOIN billing_csv_heads file
  ON (file.project_id,file.provider,file.scope_id,file.day_utc) = (b.project_id,d.provider,d.scope_id,d.day_utc)
CROSS JOIN LATERAL (
    SELECT coalesce((
        SELECT source FROM billing_source_selections s
        WHERE (s.project_id,s.provider,s.scope_id) = (b.project_id,d.provider,d.scope_id)
          AND s.effective_from <= d.day_utc ORDER BY s.effective_from DESC, s.id DESC LIMIT 1
    ),'api') AS primary_source
) choice
CROSS JOIN LATERAL (
    SELECT CASE WHEN choice.primary_source='csv' THEN file.run_id ELSE api.run_id END AS run_id
) head
LEFT JOIN LATERAL (
    SELECT id,revision_id,status,ledger_usd,difference_usd,gap_ratio,attempts_by_cost_status,
           cross_midnight_attempts,ledger_unattributed_usd
    FROM ledger_comparisons
    WHERE (project_id,provider,scope_id,day_utc,run_id)=(b.project_id,d.provider,d.scope_id,d.day_utc,d.run_id)
    UNION ALL
    SELECT NULL,NULL,status,ledger_usd,difference_usd,gap_ratio,attempts_by_cost_status,
           cross_midnight_attempts,ledger_unattributed_usd
    FROM daily_ledger_comparison_revisions
    WHERE (project_id,provider,scope_id,day_utc,run_id)=(b.project_id,d.provider,d.scope_id,d.day_utc,d.run_id)
    ORDER BY id DESC NULLS LAST LIMIT 1
) c ON true
JOIN LATERAL (
    SELECT r.id, r.status
    FROM reconciliation_runs r
    WHERE r.provider = d.provider AND r.scope_id = d.scope_id AND r.source = observed.source
      AND (r.project_id IS NULL OR r.project_id = b.project_id)
      AND r.start_day_utc <= d.day_utc AND d.day_utc < r.end_day_utc
    ORDER BY r.id DESC LIMIT 1
) latest ON true
"""
DAILY_ORDER = " ORDER BY d.day_utc DESC, d.provider, d.scope_id"
FAILED_FIRST_IMPORTS = """
SELECT provider, scope_id
FROM (
    SELECT DISTINCT ON (r.provider, r.scope_id) r.provider, r.scope_id, r.status
    FROM reconciliation_runs r
    JOIN console_billing_scopes b USING (provider, scope_id)
    WHERE b.project_id = %s AND (r.project_id IS NULL OR r.project_id = b.project_id) AND NOT EXISTS (
        SELECT 1 FROM provider_daily_costs d JOIN provider_daily_cost_revisions v USING (provider, scope_id, day_utc, run_id)
        WHERE (d.provider, d.scope_id) = (r.provider, r.scope_id) AND (v.project_id IS NULL OR v.project_id = b.project_id)
    )
    ORDER BY r.provider, r.scope_id, r.id DESC
) latest WHERE status = 'failed'
ORDER BY provider, scope_id LIMIT 100
"""

# The only dimension expressions accepted in GROUP BY.
DIMENSIONS = {
    "customer": sql.Identifier("customer"),
    "feature": sql.Identifier("feature"),
    "model": sql.SQL("coalesce(served_model, requested_model)"),
    "team": sql.Identifier("team"),
    "env": sql.Identifier("env"),
    "provider": sql.Identifier("provider"),
    "run_id": sql.Identifier("run_id"),
    "endpoint": sql.Identifier("endpoint"),
    "modality": USE_CASE_SQL,
}

PICO_USD = Decimal("0.000000000001")
NANO_USD = Decimal("0.000000001")


def report_rows(cursor, project, start, end, provider):
    query = DAILY_BASE + """
        WHERE b.project_id = %s AND d.run_id = coalesce(head.run_id, file.run_id, api.run_id)
          AND d.day_utc BETWEEN %s AND %s AND (%s = 'all' OR d.provider = %s)
    """ + DAILY_ORDER + " LIMIT 501"
    rows = annotate_billing_rows(cursor.execute(query, (project, start, end, provider, provider)).fetchall())
    for row in rows:
        if row["primary_missing"]:
            # Link to the available secondary evidence without using its financial values.
            for name in ("amount_usd", "list_amount_usd", "ledger_usd", "difference_usd", "gap_ratio",
                         "provider_requests", "ledger_attempts", "ledger_priced_attempts",
                         "attempts_by_cost_status", "ledger_unattributed_usd", "cross_midnight_attempts"):
                row[name] = None
            row.update(ready=False, comparison_status="provider_missing", comparison_id=None, ledger_revision=None)
    return attach_checks(cursor, project, rows)


REVISION_BASE = DAILY_BASE + " WHERE b.project_id = %s AND d.provider = %s AND d.scope_id = %s AND d.day_utc = %s"


def billing_revision(cursor, project, provider, scope_id, day, run_id=None, comparison_id=None):
    args = (project, provider, scope_id, day)
    if run_id is None:
        rows = cursor.execute(REVISION_BASE + " AND head.run_id = d.run_id", args).fetchall()
    else:
        rows = cursor.execute(REVISION_BASE + " AND d.run_id = %s", (*args, run_id)).fetchall()
    if not rows:
        return None
    if comparison_id is not None:
        saved = cursor.execute("""
            SELECT id::text AS comparison_id,revision_id::text AS ledger_revision,status AS comparison_status,
                   ledger_usd,difference_usd,gap_ratio,attempts_by_cost_status,cross_midnight_attempts,ledger_unattributed_usd
            FROM ledger_comparisons WHERE (project_id,provider,scope_id,day_utc,run_id,id)=(%s,%s,%s,%s,%s,%s)
        """, (*args, int(rows[0]["run_id"]), comparison_id)).fetchone()
        if not saved:
            return None
        rows[0]["is_current"] &= saved["comparison_id"] == rows[0]["comparison_id"]
        rows[0].update(saved)
    return attach_checks(cursor, project, annotate_billing_rows(rows))[0]


def billing_revisions(cursor, project, provider, scope_id, day, before):
    rows = cursor.execute(REVISION_BASE + """
        AND (%s::bigint IS NULL OR d.run_id < %s) ORDER BY d.run_id DESC LIMIT 31
    """, (project, provider, scope_id, day, before, before)).fetchall()
    return attach_checks(cursor, project, annotate_billing_rows(rows[:30])), rows[29]["run_id"] if len(rows) > 30 else None


def annotate_billing_rows(rows):
    for row in rows:
        observed = row["generated_at"] if row["billing_source"] == "csv" else row["fetched_at"]
        row["ready"] = ready_to_compare(row["provider"], row["day_utc"], observed, row["data_refreshed_at"])
        comparable = row.pop("same_basis")
        for source, time_field in (("api", "fetched_at"), ("csv", "generated_at")):
            ready = ready_to_compare(row["provider"], row["day_utc"], row.pop(f"{source}_{time_field}"),
                                     row.pop(f"{source}_refreshed"))
            comparable = comparable and ready and row[f"{source}_usd"] is not None
        row["source_difference_usd"] = None
        if comparable and row["api_usd"] != row["csv_usd"]:
            with localcontext() as ctx:
                ctx.prec = 128
                row["source_difference_usd"] = row["csv_usd"] - row["api_usd"]
        if row["ready"] and row["comparison_status"] is None and row["amount_usd"] is not None and row["amount_usd"] < 0:
            row["comparison_status"] = "provider_adjustment"
        counts = row["attempts_by_cost_status"]
        row["ledger_attempts"] = sum(counts.values()) if counts is not None else None
        row["unresolved_attempts"] = (sum(counts.values()) - counts.get("priced", 0)) if counts else None
        row["ledger_priced_attempts"] = counts.get("priced", 0) if counts is not None else None
    return rows


def usage_data(cursor, project, start, end, provider, dimension):
    parameters = (project, start, end, provider, provider)
    where = "WHERE project_id = %s AND start_day_utc BETWEEN %s AND %s AND (%s = 'all' OR provider = %s)"
    ledger = cursor.execute(f"""
        SELECT start_day_utc AS day, provider, sum(cost_pico_usd) * %s AS amount_usd,
               count(*) AS requests, count(cost_pico_usd) AS priced,
               count(*) FILTER (WHERE customer <> 'unattributed') AS attributed,
               count(recorded_at) AS timed_deliveries,
               count(*) FILTER (WHERE recorded_at - finished_at > interval '5 minutes') AS delayed_deliveries
        FROM accounting_requests {where}
        GROUP BY start_day_utc, provider ORDER BY start_day_utc, provider
    """, (PICO_USD, *parameters)).fetchall()
    groups = cursor.execute(sql.SQL("""
        SELECT {dimension} AS label, sum(cost_pico_usd) * %s AS amount_usd,
               count(*) AS requests, count(cost_pico_usd) AS priced,
               count(*) OVER () AS group_count
        FROM accounting_requests {where}
        GROUP BY 1 ORDER BY amount_usd DESC NULLS LAST, label LIMIT 100
    """).format(dimension=DIMENSIONS[dimension], where=sql.SQL(where)), (PICO_USD, *parameters)).fetchall()
    return ledger, groups


def ledger_filter(project, start, end, provider, tags):
    clauses = [sql.SQL("project_id = %s AND start_day_utc BETWEEN %s AND %s")]
    parameters = [project, start, end]
    if provider != "all":
        clauses.append(sql.SQL("provider = %s"))
        parameters.append(provider)
    for key, tag in tags.items():
        if tag:
            clauses.append(DIMENSIONS[key] + sql.SQL(" = %s"))
            parameters.append(tag)
    return sql.SQL(" AND ").join(clauses), parameters


def page_anchor(value):
    if not value:
        return None
    stamp, _, attempt = value.partition("/")
    if not re.fullmatch(r"[0-9a-f]{32}", attempt):
        raise ValueError("Invalid request cursor")
    started = datetime.fromisoformat(stamp)
    if started.utcoffset() != timezone.utc.utcoffset(None):
        raise ValueError("Request cursor must use UTC")
    return started.date(), started, attempt


def can_select(cursor, relation):
    allowed = cursor.execute(
        "SELECT has_table_privilege(to_regclass(%s), 'SELECT') AS allowed", (relation,),
    ).fetchone()
    return bool(allowed and allowed["allowed"])


def _normalize_request_row(row):
    usage = row["usage"]
    row["usage"] = (
        {key: value for key, value in usage.items() if key in USAGE_FIELDS and type(value) is int}
        if isinstance(usage, dict) else None
    )
    if row["cost_pico_usd"] is not None:
        row["cost_pico_usd"] = str(row["cost_pico_usd"])
    if row.get("original_pico_usd") is not None:
        row["original_pico_usd"] = str(row["original_pico_usd"])
    if row["cost_evidence"] is not None:
        for charge in row["cost_evidence"]["charges"]:
            for key in ("tokens", "rate_pico_usd_per_token", "cost_pico_usd"):
                charge[key] = str(charge[key])
    return row


REQUEST_SELECT = """
        SELECT started_at, finished_at, recorded_at, attempt_id, request_id, provider_request_id,
               project_id, provider, provider_account, requested_model, served_model,
               coalesce(served_model, requested_model) AS model, service_tier,
               customer, feature, team, env, run_id, status, http_status, cost_status,
               cost_pico_usd * %s AS amount_usd, cost_pico_usd, cost_evidence,
               stream, ttfb_us, usage, endpoint, price_version, price_sha256,
               ledger_revision::text, original_pico_usd::text, start_day_utc
"""


def costly_request_rows(cursor, project, start, end, provider, limit=8):
    where, parameters = ledger_filter(project, start, end, provider, {})
    where += sql.SQL(" AND cost_pico_usd IS NOT NULL")
    rows = cursor.execute(sql.SQL(REQUEST_SELECT + """
        FROM accounting_requests WHERE {where}
        ORDER BY cost_pico_usd DESC NULLS LAST, start_day_utc DESC, started_at DESC
        LIMIT %s
    """).format(where=where), (PICO_USD, *parameters, limit)).fetchall()
    return [_normalize_request_row(row) for row in rows]


def request_rows(cursor, project, start, end, provider, tags, query, after=None, attempt="", limit=50):
    where, parameters = ledger_filter(project, start, end, provider, tags)
    if query:
        match = f"%{query.replace('!', '!!').replace('%', '!%').replace('_', '!_')}%"
        where += sql.SQL(""" AND (request_id ILIKE %s ESCAPE '!' OR provider_request_id ILIKE %s ESCAPE '!'
            OR customer ILIKE %s ESCAPE '!'
            OR feature ILIKE %s ESCAPE '!' OR coalesce(served_model, requested_model) ILIKE %s ESCAPE '!')""")
        parameters += (match,) * 5
    if attempt:
        where += sql.SQL(" AND attempt_id = %s")
        parameters.append(attempt)
    totals = cursor.execute(sql.SQL("""
        SELECT count(*) AS requests, count(cost_pico_usd) AS priced,
               coalesce(sum(cost_pico_usd), 0)::text AS cost,
               coalesce(sum(cost_pico_usd) FILTER (WHERE customer = 'unattributed'), 0)::text AS unattributed
        FROM accounting_requests WHERE {where}
    """).format(where=where), parameters).fetchone()
    if after:
        where += sql.SQL(" AND (start_day_utc, started_at, attempt_id) < (%s, %s, %s)")
        parameters += after
    rows = cursor.execute(sql.SQL(REQUEST_SELECT + """
        FROM accounting_requests WHERE {where}
        ORDER BY start_day_utc DESC, started_at DESC, attempt_id DESC LIMIT %s
    """).format(where=where), (PICO_USD, *parameters, limit + 1)).fetchall()
    attach_reservations(cursor, rows)
    next_page = None
    if len(rows) > limit:
        rows = rows[:limit]
        last = rows[-1]
        next_page = f"{last['started_at'].astimezone(timezone.utc).isoformat()}/{last['attempt_id']}"
    for row in rows:
        # Send exact integers as decimal strings across the JSON/JavaScript boundary.
        _normalize_request_row(row)
    return rows, next_page, totals


def budget_rows(cursor, project, start, end, provider):
    by_state = cursor.execute("""
        SELECT b.state, count(*) AS events, sum(b.reserved_nano_usd) * %s AS reserved_usd,
               sum(b.actual_nano_usd) * %s AS actual_usd,
               count(*) FILTER (WHERE jsonb_array_length(b.soft_budgets) > 0) AS soft_events
        FROM reservations b JOIN requests r USING (start_day_utc, attempt_id)
        WHERE r.project_id = %s AND b.start_day_utc BETWEEN %s AND %s AND (%s = 'all' OR r.provider = %s)
        GROUP BY b.state ORDER BY b.state
    """, (NANO_USD, NANO_USD, project, start, end, provider, provider)).fetchall()
    activity = cursor.execute("""
        SELECT r.started_at, r.request_id, r.provider, b.state, b.reserved_nano_usd * %s AS reserved_usd,
               b.actual_nano_usd * %s AS actual_usd, b.budget_windows, b.soft_budgets
        FROM reservations b JOIN requests r USING (start_day_utc, attempt_id)
        WHERE r.project_id = %s AND b.start_day_utc BETWEEN %s AND %s AND (%s = 'all' OR r.provider = %s)
        ORDER BY r.start_day_utc DESC, r.started_at DESC, r.attempt_id DESC LIMIT 101
    """, (NANO_USD, NANO_USD, project, start, end, provider, provider)).fetchall()
    return by_state, activity


def attach_reservations(cursor, rows):
    if not rows or not can_select(cursor, "reservations"):
        return rows
    keys = [(row["start_day_utc"], row["attempt_id"]) for row in rows if row.get("attempt_id")]
    if not keys:
        return rows
    found = cursor.execute("""
        SELECT start_day_utc, attempt_id, state,
               reserved_nano_usd * %s AS reserved_usd, actual_nano_usd * %s AS actual_usd
        FROM reservations
        WHERE (start_day_utc, attempt_id) IN (SELECT * FROM unnest(%s::date[], %s::text[]))
    """, (NANO_USD, NANO_USD, [key[0] for key in keys], [key[1] for key in keys])).fetchall()
    by_key = {(row["start_day_utc"], row["attempt_id"]): row for row in found}
    for row in rows:
        reservation = by_key.get((row.get("start_day_utc"), row.get("attempt_id")))
        if reservation:
            row["reservation"] = {
                "state": reservation["state"],
                "reserved_usd": reservation["reserved_usd"],
                "actual_usd": reservation["actual_usd"],
            }
    return rows


def _avg_usd(amount, priced):
    if not priced or amount is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 128
        return amount / priced


def _with_unit_cost(rows):
    for row in rows:
        row["avg_usd_per_priced_call"] = _avg_usd(row.get("amount_usd"), row.get("priced") or 0)
    return rows


def _dimension_groups(cursor, where, parameters, dimension, limit=100):
    return cursor.execute(sql.SQL("""
        SELECT {dimension} AS label, sum(cost_pico_usd) * %s AS amount_usd,
               count(*) AS requests, count(cost_pico_usd) AS priced,
               count(*) OVER () AS group_count
        FROM accounting_requests WHERE {where}
        GROUP BY 1 ORDER BY amount_usd DESC NULLS LAST, label LIMIT %s
    """).format(dimension=DIMENSIONS[dimension], where=where), (PICO_USD, *parameters, limit)).fetchall()


def finance_snapshot(cursor, project, start, end, provider):
    """Personal-finance aggregates: feature mix, cost drivers, surfaces, health."""
    from .insights import build_insights

    where, parameters = ledger_filter(project, start, end, provider, {})
    health = cursor.execute(sql.SQL("""
        SELECT count(*) AS requests,
               count(cost_pico_usd) AS priced,
               count(*) FILTER (WHERE cost_pico_usd IS DISTINCT FROM original_pico_usd) AS corrected,
               count(*) FILTER (WHERE cost_status = 'missing_usage') AS missing_usage,
               count(*) FILTER (WHERE cost_status = 'invalid_usage') AS invalid_usage,
               count(*) FILTER (WHERE cost_status = 'unsupported_usage') AS unsupported_usage,
               count(*) FILTER (WHERE cost_status = 'unpriced') AS unpriced,
               coalesce(sum(cost_pico_usd), 0) * %s AS priced_usd,
               coalesce(sum(cost_pico_usd) FILTER (WHERE feature = 'unattributed'), 0) * %s AS unattributed_feature_usd,
               coalesce(sum(cost_pico_usd) FILTER (WHERE customer = 'unattributed'), 0) * %s AS unattributed_customer_usd
        FROM accounting_requests WHERE {where}
    """).format(where=where), (PICO_USD, PICO_USD, PICO_USD, *parameters)).fetchone()
    feature_mix = _dimension_groups(cursor, where, parameters, "feature")
    use_case_mix = _dimension_groups(cursor, where, parameters, "modality", limit=12)
    top_models = cursor.execute(sql.SQL("""
        SELECT coalesce(served_model, requested_model) AS label,
               {modality} AS modality,
               sum(cost_pico_usd) * %s AS amount_usd,
               count(*) AS requests, count(cost_pico_usd) AS priced,
               count(*) OVER () AS group_count
        FROM accounting_requests WHERE {where}
        GROUP BY 1, 2 ORDER BY amount_usd DESC NULLS LAST, label LIMIT 12
    """).format(modality=USE_CASE_SQL, where=where), (PICO_USD, *parameters)).fetchall()
    top_runs = _dimension_groups(cursor, where, parameters, "run_id", limit=12)
    top_endpoints = _dimension_groups(cursor, where, parameters, "endpoint", limit=12)
    cost_drivers = cursor.execute(sql.SQL("""
        SELECT charge->>'component' AS component,
               sum((charge->>'cost_pico_usd')::numeric) * %s AS amount_usd,
               sum((charge->>'tokens')::numeric) AS tokens
        FROM accounting_requests,
             LATERAL jsonb_array_elements(COALESCE(cost_evidence->'charges', '[]'::jsonb)) AS charge
        WHERE {where} AND cost_evidence IS NOT NULL
        GROUP BY 1 ORDER BY amount_usd DESC NULLS LAST
    """).format(where=where), (PICO_USD, *parameters)).fetchall()
    token_drivers = cursor.execute(sql.SQL("""
        SELECT coalesce(sum((usage->>'input_tokens')::bigint), 0) AS input_tokens,
               coalesce(sum((usage->>'output_tokens')::bigint), 0) AS output_tokens,
               coalesce(sum((usage->>'reasoning_tokens')::bigint), 0) AS reasoning_tokens,
               coalesce(sum((usage->>'cached_read_tokens')::bigint), 0) AS cached_read_tokens
        FROM accounting_requests WHERE {where} AND usage IS NOT NULL
    """).format(where=where), parameters).fetchone()
    feature_models = cursor.execute(sql.SQL("""
        SELECT feature, provider, coalesce(served_model, requested_model) AS model,
               sum(cost_pico_usd) * %s AS amount_usd, count(*) AS calls,
               count(cost_pico_usd) AS priced,
               bool_and(cost_pico_usd IS NOT NULL AND cost_evidence IS NOT NULL
                        AND served_model IS NOT NULL AND usage IS NOT NULL
                        AND usage ? 'input_tokens' AND usage ? 'output_tokens') AS complete,
               sum((usage->>'input_tokens')::numeric) AS inputs,
               sum(coalesce((usage->>'cached_read_tokens')::numeric,0)) AS cached,
               sum((usage->>'output_tokens')::numeric) AS outputs
        FROM accounting_requests WHERE {where}
        GROUP BY 1, 2, 3
        ORDER BY amount_usd DESC NULLS LAST, feature, provider, model
        LIMIT 200
    """).format(where=where), (PICO_USD, *parameters)).fetchall()
    api_paths = _with_unit_cost(cursor.execute(sql.SQL("""
        SELECT endpoint, coalesce(served_model, requested_model) AS model, {modality} AS modality,
               count(*) AS requests, count(cost_pico_usd) AS priced,
               sum(cost_pico_usd) * %s AS amount_usd
        FROM accounting_requests WHERE {where}
        GROUP BY 1, 2, 3
        ORDER BY amount_usd DESC NULLS LAST, endpoint, model
        LIMIT 20
    """).format(modality=USE_CASE_SQL, where=where), (PICO_USD, *parameters)).fetchall())
    model_use_cases = _with_unit_cost(cursor.execute(sql.SQL("""
        SELECT modality, model, requests, priced, amount_usd FROM (
            SELECT {modality} AS modality, coalesce(served_model, requested_model) AS model,
                   count(*) AS requests, count(cost_pico_usd) AS priced,
                   sum(cost_pico_usd) * %s AS amount_usd,
                   row_number() OVER (
                       PARTITION BY {modality}
                       ORDER BY sum(cost_pico_usd) DESC NULLS LAST, coalesce(served_model, requested_model)
                   ) AS rank
            FROM accounting_requests WHERE {where}
            GROUP BY 1, 2
        ) ranked WHERE rank <= 12
        ORDER BY amount_usd DESC NULLS LAST, modality, model
    """).format(modality=USE_CASE_SQL, where=where), (PICO_USD, *parameters)).fetchall())
    finance = {
        "health": health,
        "feature_mix": feature_mix,
        "use_case_mix": use_case_mix,
        "cost_drivers": cost_drivers,
        "token_drivers": token_drivers,
        "top_models": top_models,
        "top_runs": top_runs,
        "top_endpoints": top_endpoints,
        "feature_models": feature_models,
        "api_paths": api_paths,
        "model_use_cases": model_use_cases,
    }
    finance["insights"] = build_insights(finance)
    return finance


def _sum_usd(rows, key):
    total = None
    with localcontext() as ctx:
        ctx.prec = 128
        for row in rows:
            value = row.get(key)
            if value is None:
                continue
            total = value if total is None else total + value
    return total


def coverage_summary(reports):
    counts = {"matched": 0, "mismatch": 0, "unverified": 0, "unavailable": 0}
    for row in reports:
        status = row.get("coverage_status") or "unverified"
        if status in counts:
            counts[status] += 1
        elif row.get("ledger_revision"):
            counts["unverified"] += 1
    return counts


def import_health(reports):
    failed = [row for row in reports if row.get("latest_status") == "failed"]
    missing = [row for row in reports if row.get("primary_missing")]
    successes = [row.get("fetched_at") for row in reports if row.get("fetched_at")]
    return {
        "last_success": max(successes) if successes else None,
        "failed_latest": len(failed),
        "primary_missing_days": len(missing),
        "failed_rows": failed[:8],
        "primary_missing_rows": missing[:8],
    }


def issue_queue(cursor, workspace, project):
    if not can_select(cursor, "spend_issues"):
        return None
    counts = cursor.execute("""
        SELECT count(*) FILTER (WHERE status = 'open') AS open,
               count(*) FILTER (WHERE status = 'resolved') AS resolved
        FROM spend_issues WHERE workspace_id = %s AND project_id = %s
    """, (workspace, project)).fetchone()
    latest = cursor.execute("""
        SELECT id::text AS id, title, status, owner_subject, updated_at
        FROM spend_issues
        WHERE workspace_id = %s AND project_id = %s AND status = 'open'
        ORDER BY updated_at DESC, id DESC LIMIT 8
    """, (workspace, project)).fetchall()
    return {"open": counts["open"], "resolved": counts["resolved"], "latest": latest}


def correction_queue(cursor, workspace, project):
    if not can_select(cursor, "corrections"):
        return None
    counts = {row["status"]: row["n"] for row in cursor.execute("""
        SELECT status, count(*) AS n FROM corrections
        WHERE workspace_id = %s AND project_id = %s GROUP BY status
    """, (workspace, project)).fetchall()}
    latest = cursor.execute("""
        SELECT id::text AS id, issue_id::text AS issue_id, status, model, created_at
        FROM corrections
        WHERE workspace_id = %s AND project_id = %s
        ORDER BY created_at DESC LIMIT 8
    """, (workspace, project)).fetchall()
    pending = sum(counts.get(status, 0) for status in ("queued", "ready", "pending"))
    return {"counts": counts, "pending": pending, "latest": latest}


def price_books(cursor, project, start, end, provider):
    if not can_select(cursor, "price_versions"):
        return {"available": False, "versions": []}
    versions = cursor.execute("""
        SELECT version, sha256, effective_from, currency
        FROM price_versions ORDER BY effective_from DESC, version LIMIT 100
    """).fetchall()
    usage = {}
    if can_select(cursor, "requests"):
        usage = {
            (row["price_version"], row["price_sha256"]): row["calls"]
            for row in cursor.execute("""
                SELECT price_version, price_sha256, count(*) AS calls
                FROM accounting_requests
                WHERE project_id = %s AND start_day_utc BETWEEN %s AND %s
                  AND (%s = 'all' OR provider = %s)
                GROUP BY 1, 2
            """, (project, start, end, provider, provider)).fetchall()
        }
    for row in versions:
        row["calls"] = usage.get((row["version"], row["sha256"]), 0)
    return {"available": True, "versions": versions}


def finance_close(cursor, scope, start, end, provider, reports):
    billed = _sum_usd(reports, "amount_usd")
    ledger = _sum_usd(reports, "ledger_usd")
    difference = None
    if billed is not None and ledger is not None:
        with localcontext() as ctx:
            ctx.prec = 128
            difference = billed - ledger
    review_days = [
        row for row in reports
        if row.get("comparison_status") in {"over_threshold", "zero_baseline_mismatch", "ledger_missing", "ledger_unpriced"}
        or row.get("source_difference_usd") is not None or row.get("primary_missing")
        or row.get("coverage_status") == "mismatch" or (row.get("unresolved_attempts") or 0) > 0
    ]
    feeds = []
    if can_select(cursor, "reporting_feed_health"):
        from .feeds import health as feed_health
        feeds = feed_health(cursor, scope["project_id"])
    delayed_feeds = [
        row for row in feeds
        if (row.get("delayed") or 0) > 0 or (row.get("unpriced") or 0) > 0 or (row.get("rejected") or 0) > 0
    ]
    return {
        "provider_usd": billed,
        "ledger_usd": ledger,
        "difference_usd": difference,
        "review_days": len(review_days),
        "flagged_days": review_days[:8],
        "coverage": coverage_summary(reports),
        "imports": import_health(reports),
        "issues": issue_queue(cursor, scope["workspace_id"], scope["project_id"]),
        "corrections": correction_queue(cursor, scope["workspace_id"], scope["project_id"]),
        "feeds": feeds,
        "feed_alerts": delayed_feeds[:8],
    }


def console_data(cursor, *, scope, start, end, provider, view, dimension, query, tags, after, attempt):
    project = scope["project_id"]
    permissions = cursor.execute("""
        SELECT has_table_privilege('requests', 'SELECT') AS ledger,
               has_table_privilege('reservations', 'SELECT') AS reservations
    """).fetchone()
    data = {"status": "ok", "permissions": permissions, "start": start, "end": end, "scope": scope}
    if permissions["ledger"] and view in {"overview", "finance", "spend", "requests", "budgets", "investigate"}:
        data["providers"] = [
            row["provider"] for row in cursor.execute("""
                SELECT DISTINCT provider FROM accounting_requests
                WHERE project_id = %s AND start_day_utc BETWEEN %s AND %s
                ORDER BY provider LIMIT 128
            """, (project, start, end))
        ]
    if view in {"overview", "reconciliation", "finance"}:
        data["reports"] = report_rows(cursor, project, start, end, provider)
    if view in {"overview", "spend"} and permissions["ledger"]:
        data["ledger"], data["groups"] = usage_data(cursor, project, start, end, provider, dimension)
    if view == "overview" and permissions["ledger"]:
        data["costly_requests"] = costly_request_rows(cursor, project, start, end, provider)
        # Compact insight strip for Overview.
        data["insights"] = finance_snapshot(cursor, project, start, end, provider).get("insights", [])[:3]
    if view == "finance":
        data["close"] = finance_close(cursor, scope, start, end, provider, data.get("reports") or [])
        data["prices"] = price_books(cursor, project, start, end, provider)
        if permissions["ledger"]:
            data["finance"] = finance_snapshot(cursor, project, start, end, provider)
            data["costly_requests"] = costly_request_rows(cursor, project, start, end, provider)
    if view == "requests" and permissions["ledger"]:
        data["requests"], data["next_page"], data["request_totals"] = request_rows(
            cursor, project, start, end, provider, tags, query, after, attempt,
        )
    if view == "budgets" and permissions["ledger"] and permissions["reservations"]:
        data["budget_summary"], data["budgets"] = budget_rows(cursor, project, start, end, provider)
    if view == "sources":
        data["imports"] = cursor.execute("""
            SELECT r.id::text AS run_id, r.source, r.generated_at, r.provider, r.scope_id, r.start_day_utc, r.end_day_utc, r.started_at, r.finished_at, r.status, r.error_code
            FROM reconciliation_runs r JOIN console_billing_scopes b USING (provider, scope_id)
            WHERE b.project_id = %s AND (r.project_id IS NULL OR r.project_id = b.project_id)
              AND r.start_day_utc <= %s AND r.end_day_utc > %s AND (%s = 'all' OR r.provider = %s)
            ORDER BY r.started_at DESC, r.id DESC LIMIT 101
        """, (project, end, start, provider, provider)).fetchall()
    return data
