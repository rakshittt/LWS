import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from html import escape
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from psycopg import Error as PostgresError
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from lws.billing.worker import BillingScope
from lws.db import ROOT, connect
from .envload import load_local_env

load_local_env()

from .access import issue_write_enabled, request_subject, scoped_cursor
from .auth_pages import router as auth_routes
from .billing import router as billing_routes, settings as billing_settings
from .console_data import (
    FAILED_FIRST_IMPORTS, billing_revision, billing_revisions, console_data, page_anchor, price_books, report_rows,
)
from .corrections import router as correction_routes
from .feeds import health as feed_health, router as feed_routes
from .investigation import Windows, compare_spend, comparison_csv
from .issue_evidence import evidence_digest, json_payload
from .demo_data import demo_billing, demo_snapshot
from .marketing import marketing_page
from .saas import finance_mode, pilot_mode, saas_database_url, saas_mode
from .session_auth import current_account
from .spend_issues import router as issue_routes
from .workspace_api import router as workspace_routes

ASSETS = Path(__file__).with_name("static")

STATUS = {
    "provider_missing": "Provider data missing",
    "provisional": "Provisional",
    "ledger_missing": "Ledger data missing",
    "ledger_unpriced": "Ledger requests unpriced",
    "provider_adjustment": "Provider adjustment",
    "zero_baseline_mismatch": "Provider reports zero",
    "over_threshold": "Gap over 2%",
    "within_threshold": "Within 2%",
}
PROVIDER = {"openai": "OpenAI", "anthropic": "Anthropic"}
COST_STATUS = {
    "missing_usage": "missing usage",
    "unpriced": "missing price",
    "invalid_usage": "invalid usage",
    "unsupported_usage": "unsupported usage",
}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_hosts = ["127.0.0.1", "localhost", *(
    name.strip() for name in os.environ.get("LWS_DASHBOARD_HOSTS", "").split(",") if name.strip()
)]
if saas_mode() and not pilot_mode() and os.environ.get("LWS_ALLOW_ANY_HOST", "").lower() in {"1", "true", "yes"}:
    _hosts.append("*")
elif saas_mode() and not any(h not in {"127.0.0.1", "localhost"} for h in _hosts):
    # Local SaaS without explicit public hosts: allow loopback only (set LWS_DASHBOARD_HOSTS in prod).
    pass
app.add_middleware(TrustedHostMiddleware, allowed_hosts=_hosts or ["127.0.0.1", "localhost"], www_redirect=False)
app.mount("/assets", StaticFiles(directory=ASSETS), name="assets")

SDK_FILES = {
    "python/lws.py": Path("python/lws.py"),
    "python/import_records.py": Path("python/import_records.py"),
    "typescript/lws.ts": Path("typescript/lws.ts"),
}


def resolve_sdk(path: str) -> Path | None:
    relative = SDK_FILES.get(path)
    if relative is None:
        return None
    here = Path(__file__).resolve()
    for candidate in (
        here.parent / "sdk" / relative,
        here.parent / "sdk" / (str(relative) + ".txt"),
        here.parents[2] / "sdks" / relative,
        ROOT / "sdks" / relative,
        Path.cwd() / "sdks" / relative,
    ):
        if candidate.is_file():
            return candidate
    return None


@app.get("/sdk/{path:path}")
def sdk_file(path: str):
    target = resolve_sdk(path)
    if target is None:
        raise HTTPException(404, "Unknown SDK file")
    body = target.read_text(encoding="utf-8")
    if path == "python/import_records.py":
        body = body.replace("from .lws import", "from lws import")
    media = "text/plain; charset=utf-8" if path.endswith(".py") else "text/typescript; charset=utf-8"
    return Response(body, media_type=media, headers={
        "Cache-Control": "no-store",
        "Content-Disposition": f'attachment; filename="{Path(path).name}"',
        "X-Content-Type-Options": "nosniff",
    })
app.include_router(issue_routes)
app.include_router(billing_routes)
app.include_router(feed_routes)
app.include_router(correction_routes)
app.include_router(auth_routes)
app.include_router(workspace_routes)


@app.get("/healthz")
def live():
    return Response(status_code=204)


@app.get("/readyz")
def ready():
    if pilot_mode():
        if len(os.getenv("LWS_SESSION_SECRET", "")) < 32:
            print("readyz: LWS_SESSION_SECRET is missing or shorter than 32 characters", flush=True)
            return Response(status_code=503)
        checks = (
            (saas_database_url(), "SELECT email FROM pilot_invitations LIMIT 0", "auth database"),
            (os.getenv("LWS_DASHBOARD_DATABASE_URL") or saas_database_url(),
             "SELECT id FROM console_projects LIMIT 0", "dashboard database"),
        )
        try:
            for dsn, query, label in checks:
                if not dsn:
                    print(f"readyz: {label} is not configured", flush=True)
                    return Response(status_code=503)
                with connect(dsn) as db:
                    db.execute(query)
        except PostgresError as exc:
            print(f"readyz: database unavailable ({exc.__class__.__name__})", flush=True)
            return Response(status_code=503)
        return Response(status_code=204)
    dsn = saas_database_url() if saas_mode() else os.environ.get("LWS_DASHBOARD_DATABASE_URL")
    if not dsn:
        if saas_mode():
            print("readyz: SaaS database is not configured", flush=True)
            return Response(status_code=503)
        return Response(status_code=204)
    try:
        with connect(dsn) as db, db.transaction():
            db.execute("SET LOCAL statement_timeout = '1s'")
            db.execute("SELECT 1")
    except PostgresError as exc:
        print(f"readyz: database unavailable ({exc.__class__.__name__})", flush=True)
        return Response(status_code=503)
    return Response(status_code=204)


@app.get("/")
def home(request: Request):
    # Saved dashboard links predate the marketing homepage.
    if "view" in request.query_params or "demo" in request.query_params:
        params = [(key, value) for key, value in request.query_params.multi_items()
                  if key in {"view", "provider", "days", "dimension", "q"}]
        target = "/console?" + urlencode(params) if params else "/console"
        return RedirectResponse(target, status_code=307)
    return marketing_page("home", account=current_account(request) if saas_mode() else None)


@app.get("/product")
@app.get("/providers")
@app.get("/security")
@app.get("/docs")
@app.get("/changelog")
def site_page(request: Request):
    return marketing_page(request.url.path.removeprefix("/"))


def console_file(frame_ancestors):
    headers = {
        **HEADERS,
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; "
        f"style-src 'self'; font-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors {frame_ancestors}; base-uri 'none'",
    }
    page = ASSETS / "index.html"
    if pilot_mode():
        content = page.read_text(encoding="utf-8").replace(
            "<strong>Self-hosted</strong>", '<strong><a href="/settings">Pilot settings</a></strong>'
        ).replace("Cost Gateway", "Finance")
        return HTMLResponse(content, headers=headers)
    return FileResponse(page, headers=headers)


def public_demo(request: Request):
    # A legacy demo parameter must never replace an authenticated financial report.
    if pilot_mode() or "x-lws-proxy-token" in request.headers or not request.scope.get("query_string"):
        return False
    return request.query_params.get("demo") == "1" and not (saas_mode() and current_account(request))


@app.get("/console")
def console(request: Request):
    if saas_mode() and not current_account(request) and not public_demo(request):
        return RedirectResponse("/login", status_code=307)
    if pilot_mode() and "demo" in request.query_params:
        return RedirectResponse("/console?" + urlencode({k: v for k, v in request.query_params.items() if k != "demo"}))
    return console_file("'none'")


@app.get("/preview")
def workspace_preview(request: Request):
    if not public_demo(request):
        if saas_mode() and not current_account(request):
            return RedirectResponse("/login", status_code=307)
        request_subject(request)
    return console_file("'self'")


class ConsoleQuery(BaseModel):
    view: Literal["overview", "finance", "reconciliation", "spend", "requests", "budgets", "sources", "investigate"] = "finance"
    provider: str = Field("all", pattern=r"^[a-z][a-z0-9-]{0,47}$")
    days: int = Field(7, ge=1, le=90)
    dimension: Literal[
        "customer", "feature", "model", "team", "env", "provider", "run_id", "endpoint", "modality",
    ] = "customer"
    q: str = Field("", max_length=150)
    workspace: str = Field("", max_length=128)
    project: str = Field("", max_length=128)
    customer: str = Field("", max_length=128)
    feature: str = Field("", max_length=128)
    env: str = Field("", max_length=128)
    team: str = Field("", max_length=128)
    model: str = Field("", max_length=200)
    run_id: str = Field("", max_length=128)
    endpoint: str = Field("", max_length=200)
    modality: str = Field("", max_length=64)
    previous_end: date | None = None
    current_end: date | None = None
    window_days: int = Field(7, ge=1, le=31)
    start: date | None = None
    end: date | None = None
    after: str = Field("", max_length=75)
    ledger_revision: int | None = Field(None, ge=1, le=2**63-1)
    attempt: str = Field("", pattern=r"^(?:[0-9a-f]{32})?$")

    def tags(self):
        return {
            key: getattr(self, key)
            for key in ("customer", "feature", "env", "team", "model", "run_id", "endpoint", "modality")
        }

    def compare_windows(self, today):
        try:
            return Windows.build(today, self.window_days, self.current_end, self.previous_end)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None


class BillingQuery(BaseModel):
    provider: Literal["openai", "anthropic"]
    scope_id: str = Field(max_length=135)
    day: date
    workspace: str = Field("", max_length=128)
    project: str = Field("", max_length=128)
    run_id: int | None = Field(None, ge=1, le=2**63 - 1)
    comparison_id: int | None = Field(None, ge=1, le=2**63 - 1)
    before: int | None = Field(None, ge=1, le=2**63 - 1)


@app.get("/api/billing/revisions")
def billing_history(request: Request, options: Annotated[BillingQuery, Query()]):
    try:
        BillingScope(options.provider, options.scope_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    key = (options.provider, options.scope_id, options.day)
    if public_demo(request):
        return JSONResponse(json_payload(demo_billing(options)), headers=HEADERS)
    with scoped_cursor(request, options.workspace, options.project) as (cursor, scope, _):
        project = scope["project_id"]
        rows, next_page = billing_revisions(cursor, project, *key, options.before)
        selected = billing_revision(cursor, project, *key, options.run_id, options.comparison_id)
        comparisons = cursor.execute("""
            SELECT id::text AS comparison_id, revision_id::text AS ledger_revision, compared_at,
                   status AS comparison_status, ledger_usd, difference_usd, selection_id::text, rule_version
            FROM ledger_comparisons WHERE (project_id,provider,scope_id,day_utc,run_id)=(%s,%s,%s,%s,%s)
            ORDER BY id DESC LIMIT 100
        """, (project, *key, int(selected["run_id"]))).fetchall() if selected else []
        if selected is None and options.run_id is None and options.comparison_id is None and rows:
            raise HTTPException(409, "Primary billing source missing. Choose a specific revision.")
    if selected is None:
        raise HTTPException(404, "Billing revision not found in this project")
    payload = {
        "status": "ok", "scope": scope, "permissions": {"issue_write": issue_write_enabled(scope)},
        "revisions": rows, "selected_revision": selected, "next_page": next_page, "comparisons": comparisons,
    }
    return JSONResponse(json_payload(payload), headers=HEADERS)


def pin_ledger(cursor, project, revision):
    if revision is None:
        return
    if not cursor.execute("""
        SELECT 1 FROM ledger_revisions WHERE project_id=%s AND id=%s
        AND has_table_privilege('requests','SELECT')
    """, (project, revision)).fetchone():
        raise HTTPException(404, "Ledger revision unavailable in this project")
    cursor.execute("SELECT set_config('lws.ledger_revision',%s,true)", (str(revision),))


def request_dates(options, today):
    start, end = options.start, options.end
    if start is None and end is None:
        return today - timedelta(days=options.days - 1), today
    if start is None or end is None or not today - timedelta(days=366) <= start <= end <= today or (end - start).days >= 90:
        raise HTTPException(422, "Choose a valid request interval of up to 90 days within the last 366 days")
    return start, end


class PriceQuery(BaseModel):
    provider: str = Field("all", pattern=r"^[a-z][a-z0-9-]{0,47}$")
    days: int = Field(7, ge=1, le=90)
    workspace: str = Field("", max_length=128)
    project: str = Field("", max_length=128)
    start: date | None = None
    end: date | None = None


@app.get("/api/prices")
def prices(request: Request, options: Annotated[PriceQuery, Query()]):
    today = datetime.now(timezone.utc).date()
    start, end = request_dates(options, today)
    if not (os.environ.get("LWS_DASHBOARD_DATABASE_URL") or (saas_mode() and saas_database_url())):
        return JSONResponse({"status": "unconfigured"}, headers=HEADERS)
    with scoped_cursor(request, options.workspace, options.project) as (cursor, scope, _):
        payload = price_books(cursor, scope["project_id"], start, end, options.provider)
        payload.update(status="ok", scope=scope, start=start, end=end)
    return JSONResponse(json_payload(payload), headers=HEADERS)


@app.get("/api/console")
def console_snapshot(request: Request, options: Annotated[ConsoleQuery, Query()]):
    today = datetime.now(timezone.utc).date()
    start, end = request_dates(options, today)
    filters = {
        "start": start, "end": end, "provider": options.provider,
        "view": options.view, "dimension": options.dimension, "query": options.q.strip(),
    }
    windows = options.compare_windows(today) if options.view == "investigate" else None
    if windows:
        filters.update(start=windows.previous_start, end=windows.current_end)
    try:
        after = page_anchor(options.after)
    except ValueError:
        raise HTTPException(422, "Invalid request cursor") from None
    tags = options.tags()
    if public_demo(request):
        return JSONResponse(json_payload(demo_snapshot(options)), headers=HEADERS)
    if not (os.environ.get("LWS_DASHBOARD_DATABASE_URL") or (saas_mode() and saas_database_url())):
        return JSONResponse({"status": "unconfigured"}, headers=HEADERS)
    with scoped_cursor(request, options.workspace, options.project) as (cursor, scope, _):
        if options.ledger_revision and options.view not in {"requests", "finance", "spend", "investigate"}:
            raise HTTPException(422, "Choose a ledger view for a saved revision")
        pin_ledger(cursor, scope["project_id"], options.ledger_revision)
        payload = console_data(cursor, **filters, scope=scope, tags=tags, after=after, attempt=options.attempt)
        payload["permissions"]["issue_write"] = issue_write_enabled(scope)
        if options.ledger_revision:
            payload["ledger_revision"] = str(options.ledger_revision)
        if options.view == "sources":
            payload["billing"] = billing_settings(cursor, scope)
            payload["billing"]["approvals"] = scope["role"] == "admin" and finance_mode() and bool(os.getenv("LWS_FINANCE_DATABASE_URL"))
            payload["feeds"] = feed_health(cursor, scope["project_id"])
        if windows and payload["permissions"]["ledger"]:
            payload["comparison"] = compare_spend(cursor, scope["project_id"], windows, options.provider, options.dimension, tags)
            payload["comparison"]["fingerprint"] = evidence_digest(payload["comparison"])
    if options.view == "requests" and options.attempt and not payload.get("requests"):
        raise HTTPException(404, "Request not found in this project and date range")
    return JSONResponse(json_payload(payload), headers=HEADERS)


@app.get("/api/investigation/export")
def investigation_export(request: Request, options: Annotated[ConsoleQuery, Query()]):
    today = datetime.now(timezone.utc).date()
    windows = options.compare_windows(today)
    tags = options.tags()
    with scoped_cursor(request, options.workspace, options.project) as (cursor, scope, _):
        if not cursor.execute("SELECT has_table_privilege('requests', 'SELECT') AS allowed").fetchone()["allowed"]:
            raise HTTPException(403, "Ledger access required")
        pin_ledger(cursor, scope["project_id"], options.ledger_revision)
        comparison = compare_spend(cursor, scope["project_id"], windows, options.provider, options.dimension, tags)
        if options.ledger_revision:
            comparison["ledger_revision"] = str(options.ledger_revision)
    return Response(comparison_csv(comparison, scope, options.provider, tags), media_type="text/csv", headers={
        **HEADERS, "Content-Disposition": 'attachment; filename="lws-spend-comparison.csv"',
    })


def money(value):
    if value is None:
        return "—"
    units, _, decimals = format(value.copy_abs(), ",f").partition(".")
    sign = "-" if value < 0 else ""
    return f"{sign}${units}.{decimals.rstrip('0').ljust(2, '0')}"


def timestamp(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def render_row(row):
    status = row["comparison_status"]
    label = STATUS.get(status)
    note = []
    if label is None:
        label = "Provider only"
        if row["amount_usd"] is None:
            note.append("Provider data missing")
        elif not row["ready"]:
            note.append("Provisional")

    if row["primary_missing"]:
        note.append(f'{row["primary_source"].upper()} primary missing')
    if row["source_difference_usd"] is not None:
        note.append(f'Source discrepancy · CSV minus API {money(row["source_difference_usd"])}')
    if row["latest_status"] == "failed":
        note.append("Refresh failed. Showing last saved result.")
    elif row["latest_status"] == "running":
        note.append("Latest import is pending")
    elif row["latest_run_id"] != row["run_id"]:
        note.append("Latest refresh supplied no newer total")

    with localcontext() as ctx:
        ctx.prec = 128
        gap = f'{row["gap_ratio"]:.4%}' if row["gap_ratio"] is not None else "—"
    delta = row["difference_usd"]
    if delta:
        higher = "provider higher" if delta > 0 else "LWS higher"
        gap = f"{gap} · {money(delta.copy_abs())} {higher}" if gap != "—" else f"{money(delta.copy_abs())} {higher}"

    counts = row["attempts_by_cost_status"] or {}
    evidence = [f"{counts[key]} {name}" for key, name in COST_STATUS.items() if counts.get(key)]
    check = row.get("coverage_check")
    if check:
        evidence.append(f"Check {check['id']} · Web calls missing {check['missing_web']} of {check['expected_web']} · "
                        f"Jobs missing {check['missing_job']} of {check['expected_job']} · "
                        f"Unexpected IDs {check['unexpected']} · Extra occurrences of reported IDs {check['duplicate_ids']}")
    elif row.get("ledger_revision"):
        note.append("Independent coverage " + row.get("coverage_status", "unverified"))
    if row["cross_midnight_attempts"]:
        evidence.append(f'{row["cross_midnight_attempts"]} crossed midnight UTC')
    if row["list_amount_usd"] is not None and row["list_amount_usd"] > row["amount_usd"]:
        evidence.append(f'Provider discount · {money(row["list_amount_usd"])} list')
    if status == "over_threshold" and not evidence:
        evidence.append("Cause unknown")

    scope_kind = "Project" if row["provider"] == "openai" else "Messages workspace"
    cells = [
        escape(str(row["day_utc"])),
        f'<strong>{PROVIDER[row["provider"]]}</strong><small>{scope_kind} · {escape(row["scope_id"])}</small>',
        money(row["amount_usd"]),
        money(row["ledger_usd"]),
        gap,
        escape(label) + (f'<small>{escape(" · ".join(note))}</small>' if note else ""),
        escape(" · ".join(evidence) or "—"),
        timestamp(row["fetched_at"]),
    ]
    if row["data_refreshed_at"]:
        cells[-1] += f'<small>Provider through {timestamp(row["data_refreshed_at"])}</small>'
    review = (status in {"over_threshold", "zero_baseline_mismatch", "ledger_missing", "ledger_unpriced"}
              or row["source_difference_usd"] is not None or row.get("unresolved_attempts")
              or row.get("coverage_status") == "mismatch" or row["primary_missing"])
    style = ' class="flagged"' if review else ""
    return f"<tr{style}>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def render_page(rows, first_failures, *, unavailable=False):
    if unavailable:
        report = "<p>The report is temporarily unavailable.</p>"
    elif not rows:
        report = "<p>No daily totals are available. Run the provider import to populate this report.</p>"
    else:
        report = (
            '<div class="table-scroll"><table><thead><tr><th>UTC day</th><th>Billing scope</th>'
            "<th>Provider USD</th><th>LWS USD</th><th>Gap</th><th>Status</th><th>Evidence</th>"
            "<th>Last imported</th></tr></thead><tbody>"
            + "".join(render_row(row) for row in rows)
            + "</tbody></table></div>"
        )
    issues = "".join(
        f'<li>{PROVIDER[item["provider"]]} · {escape(item["scope_id"])} import failed.</li>'
        for item in first_failures
    )
    if issues:
        issues = f"<ul>{issues}</ul>"
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>LWS Daily Spend</title>
<style>
body {{ color: #202c3c; background: #f5f7fb; margin: 0; font: 15px/1.5 system-ui, sans-serif }}
main {{ max-width: 1300px; margin: auto; padding: clamp(16px, 4vw, 48px) }}
h1 {{ color: #10244b; font-size: clamp(26px, 4vw, 38px); margin: 0 0 18px }}
.table-scroll {{ overflow-x: auto; border: 1px solid #d9e1ef; border-radius: 10px; background: white }}
table {{ width: 100%; border-collapse: collapse; text-align: left; font-variant-numeric: tabular-nums }}
td, th {{ padding: 12px 14px; vertical-align: top; border-bottom: 1px solid #d9e1ef }}
th {{ background: #eaf0fb; white-space: nowrap }}
td:first-child {{ white-space: nowrap }}
small {{ display: block; color: #485975; min-width: 115px; overflow-wrap: anywhere }}
.flagged td:nth-child(6) {{ color: #8c2f07; font-weight: 700 }}
</style></head><body><main><h1>Daily spend reconciliation</h1>{issues}{report}</main></body></html>"""


@app.get("/report", response_class=HTMLResponse)
def dashboard(request: Request, workspace: str = Query("", max_length=128), project: str = Query("", max_length=128)):
    if not os.environ.get("LWS_DASHBOARD_DATABASE_URL"):
        return HTMLResponse(render_page([], [], unavailable=True), status_code=503, headers=HEADERS)
    with scoped_cursor(request, workspace, project) as (cursor, scope, _):
        today = datetime.now(timezone.utc).date()
        rows = report_rows(cursor, scope["project_id"], today - timedelta(days=89), today, "all")
        first_failures = cursor.execute(FAILED_FIRST_IMPORTS, (scope["project_id"],)).fetchall()
    return HTMLResponse(render_page(rows, first_failures), headers=HEADERS)


HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
}
