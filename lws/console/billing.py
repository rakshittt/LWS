"""Self-hosted billing controls. Provider credentials never enter this API."""

import os
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from lws.billing.cost_files import MAX_BYTES, confirm_cost_file, parse_cost_file
from lws.billing.providers import ImportErrorCode
from lws.billing.worker import BillingScope
from .access import scoped_cursor
from .issue_evidence import evidence_digest, json_payload
from .saas import finance_mode, pilot_mode

router = APIRouter(prefix="/api/billing")
Identifier = Annotated[str, Field(min_length=1, max_length=128)]


def response(payload):
    return JSONResponse(json_payload(payload), headers={"Cache-Control": "no-store"})


def settings(cursor, scope):
    project = scope["project_id"]
    sources = cursor.execute("""
        SELECT b.provider, b.scope_id, coalesce(current_choice.source, 'api') AS primary_source,
               current_choice.effective_from, coalesce(latest.id, 0)::text AS version,
               refresh.api_success, refresh.csv_success
        FROM console_billing_scopes b
        LEFT JOIN LATERAL (
            SELECT source, effective_from FROM billing_source_selections s
            WHERE (s.project_id,s.provider,s.scope_id) = (b.project_id,b.provider,b.scope_id)
              AND effective_from <= (now() AT TIME ZONE 'UTC')::date
            ORDER BY effective_from DESC, id DESC LIMIT 1
        ) current_choice ON true
        LEFT JOIN LATERAL (
            SELECT id FROM billing_source_selections s
            WHERE (s.project_id,s.provider,s.scope_id) = (b.project_id,b.provider,b.scope_id)
            ORDER BY id DESC LIMIT 1
        ) latest ON true
        LEFT JOIN LATERAL (
            SELECT max(finished_at) FILTER (WHERE source='api') AS api_success,
                   max(finished_at) FILTER (WHERE source='csv') AS csv_success
            FROM reconciliation_runs r WHERE r.status='succeeded'
              AND (r.project_id,r.provider,r.scope_id) = (b.project_id,b.provider,b.scope_id)
        ) refresh ON true
        WHERE b.project_id=%s ORDER BY b.provider,b.scope_id
    """, (project,)).fetchall()
    decisions = cursor.execute("""
        SELECT s.id::text, s.provider, s.scope_id, s.effective_from, s.source, s.selected_at
        FROM billing_source_selections s JOIN console_billing_scopes b USING (project_id, provider, scope_id)
        WHERE s.project_id=%s ORDER BY s.id DESC LIMIT 100
    """, (project,)).fetchall()
    origin = os.environ.get("LWS_COLLECTOR_ORIGIN", "").strip().rstrip("/")
    return {"sources": sources, "selections": decisions,
            "pilot": pilot_mode(),
            "can_manage": scope["role"] == "admin" and finance_mode() and bool(os.getenv("LWS_BILLING_DATABASE_URL")),
            "collector_origin": origin,
            "reporting_enabled": bool(origin)}


@router.get("/sources")
def get_sources(request: Request, workspace: Identifier, project: Identifier):
    with scoped_cursor(request, workspace, project) as (cursor, scope, _):
        return response(settings(cursor, scope))


class Target(BaseModel, extra="forbid"):
    workspace: Identifier
    project: Identifier
    provider: Literal["openai", "anthropic"]
    scope_id: str = Field(min_length=1, max_length=140)


class Selection(Target):
    source: Literal["api", "csv"]
    effective_from: date
    version: int = Field(ge=0, le=2**63-1)


def authorize(request, cursor, scope, target):
    if (scope["role"] != "admin" or request.headers.get("x-lws-billing") != "1"
            or request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")):
        raise HTTPException(403, "Workspace administrator and same-origin request required")
    try:
        billing = BillingScope(target.provider, target.scope_id)
    except ValueError:
        raise HTTPException(422, "Invalid billing scope") from None
    if not cursor.execute("""
        SELECT 1 FROM console_billing_scopes WHERE project_id=%s AND provider=%s AND scope_id=%s
    """, (scope["project_id"], billing.provider, billing.scope_id)).fetchone():
        raise HTTPException(403, "Billing scope unavailable in this project")
    return billing


@router.post("/sources")
def select_source(request: Request, target: Selection):
    with scoped_cursor(request, target.workspace, target.project, writable=True, billing=True) as (cursor, scope, subject):
        billing = authorize(request, cursor, scope, target)
        key = (target.project, billing.provider, billing.scope_id)
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 4))", (billing.scope_id,))
        change = cursor.execute("""
            INSERT INTO billing_source_selections
                (project_id,provider,scope_id,effective_from,source,selected_by,previous_id)
            SELECT %s,%s,%s,%s,%s,%s,%s
            WHERE %s = (SELECT coalesce(max(id),0) FROM billing_source_selections
                        WHERE project_id=%s AND provider=%s AND scope_id=%s)
            ON CONFLICT DO NOTHING RETURNING id::text
        """, (*key, target.effective_from, target.source, subject, target.version, target.version, *key)).fetchone()
        if not change:
            raise HTTPException(409, "Billing policy changed. Refresh before saving.")
        return response({"version": change["id"]})


async def csv_body(request: Request):
    if request.headers.get("content-type", "").split(";")[0] != "text/csv":
        raise HTTPException(415, "Send a UTF-8 CSV file")
    if request.headers.get("x-lws-billing") != "1" or not finance_mode():
        raise HTTPException(403, "Local billing administration required")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "CSV exceeds 64 KiB")
        raw.extend(chunk)
    return bytes(raw)


def import_file(request, target, raw, preview_id=None):
    with scoped_cursor(request, target.workspace, target.project, writable=True, billing=True) as (cursor, scope, subject):
        billing = authorize(request, cursor, scope, target)
        try:
            report = parse_cost_file(raw, billing, datetime.now(timezone.utc))
        except ImportErrorCode as exc:
            raise HTTPException(422, str(exc)) from None
        # Bind confirmation to this file, identity and project without storing a draft or raw rows.
        expected = evidence_digest(["lws-cost-v1", subject, target.model_dump(), report.fingerprint])
        if preview_id is None:
            return response({"preview_id": expected, **report.summary()})
        if preview_id != expected:
            raise HTTPException(409, "Preview changed. Preview the file again.")
        with cursor.connection.cursor() as writer:
            return response(confirm_cost_file(writer, target.project, subject, report))


@router.post("/imports/preview")
async def preview(request: Request, target: Annotated[Target, Depends()]):
    return await run_in_threadpool(import_file, request, target, await csv_body(request))


@router.post("/imports/{preview_id}/confirm")
async def confirm(request: Request, preview_id: str, target: Annotated[Target, Depends()]):
    return await run_in_threadpool(import_file, request, target, await csv_body(request), preview_id)
