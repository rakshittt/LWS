"""Customer-managed approvals for corrections to saved reporting charges."""

from datetime import date, datetime, timedelta, timezone
from decimal import localcontext
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from lws.billing.corrections import ENGINE, current, days, preview_hash, publish
from .access import scoped_cursor
from .billing import Identifier, response
from .demo_data import demo_corrections
from .saas import finance_mode, pilot_mode
from .console_data import billing_revision
from .issue_evidence import evidence_digest
from .spend_issues import IdempotencyKey

router = APIRouter(prefix="/api")


class Scope(BaseModel, extra="forbid"):
    workspace: Identifier
    project: Identifier


class Proposal(Scope):
    issue_id: UUID
    start: date
    end: date
    model: str = Field(pattern="^[A-Za-z0-9._:/-]{1,128}$")
    tier: str = Field(pattern="^[a-z0-9_-]{1,48}$")
    component: Literal["input", "output", "cache_read", "cache_write_5m", "cache_write_1h",
                       "cache_write_30m", "cache_write_12h"]
    long_context: bool = False
    rate: str = Field(pattern=r"^(0|[1-9][0-9]{0,9})(\.[0-9]{1,6})?$")
    reason: str = Field(min_length=1, max_length=500)
    source: str = Field(min_length=1, max_length=250)


class Action(Scope):
    version: int = Field(ge=1)
    action: Literal["submit", "publish", "approve", "reject", "reverse"]
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    reason: str = Field(default="", max_length=500)


class PolicyChange(Scope):
    version: int = Field(ge=1)
    action: Literal["enable", "request_disable", "approve_disable", "cancel_disable"]


def admin(scope):
    if scope["role"] != "admin":
        raise HTTPException(403, "Workspace administrator required")


def start(cursor, request, scope, actor, payload, operation, target):
    admin(scope)
    if request.headers.get("x-lws-finance") != "1" or request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise HTTPException(403, "Use the local finance console")
    workspace = scope["workspace_id"]
    # Serialize workspace policy changes, approvals and idempotent retries together.
    cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 7))", (workspace,))
    if not cursor.execute("""
        SELECT 1 FROM console_memberships WHERE workspace_id=%s AND subject=%s AND role='admin'
    """, (workspace,actor)).fetchone():
        raise HTTPException(403, "Administrator access was revoked")
    digest = evidence_digest([str(target), payload.model_dump(mode="json")])
    previous = cursor.execute("""
        SELECT request_hash,detail FROM finance_events WHERE workspace_id=%s AND actor=%s AND operation_id=%s
    """, (workspace,actor,operation)).fetchone()
    if previous and digest != previous["request_hash"]:
        raise HTTPException(409, "This action key was used for another request")
    cursor.execute("INSERT INTO correction_policy(workspace_id) VALUES (%s) ON CONFLICT DO NOTHING", (workspace,))
    rule = cursor.execute("SELECT * FROM correction_policy WHERE workspace_id=%s FOR UPDATE", (workspace,)).fetchone()
    return rule, digest, previous


def audit(cursor, body, actor, operation, digest, action, result, correction=None):
    cursor.execute("""
        INSERT INTO finance_events(workspace_id,project_id,correction_id,actor,operation_id,request_hash,action,detail)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
    """, (body.workspace,body.project,correction,actor,operation,digest,action,Jsonb(result)))
    return response(result)


@router.get("/workspaces/{workspace}/approval-policy")
def policy(request: Request, workspace: Identifier, project: Identifier):
    with scoped_cursor(request, workspace, project, finance=True) as (cursor, scope, _):
        admin(scope)
        rule = cursor.execute("SELECT * FROM correction_policy WHERE workspace_id=%s", (workspace,)).fetchone()
        history = cursor.execute("""
            SELECT actor,action,happened_at FROM finance_events WHERE workspace_id=%s AND correction_id IS NULL
            ORDER BY happened_at DESC LIMIT 100
        """, (workspace,)).fetchall()
        return response({"policy": rule or {"version": 1, "independent": False}, "history": history})


@router.post("/workspaces/{workspace}/approval-policy")
def change_policy(request: Request, workspace: Identifier, body: PolicyChange, operation: IdempotencyKey):
    if workspace != body.workspace:
        raise HTTPException(403, "Workspace mismatch")
    with scoped_cursor(request, workspace, body.project, finance=True, writable=True) as (cursor, scope, actor):
        rule, digest, previous = start(cursor, request, scope, actor, body, operation, "policy")
        if previous:
            return response(previous["detail"])
        independent, pending = rule["independent"], rule["pending_disable_by"]
        if rule["version"] != body.version:
            raise HTTPException(409, "Policy changed. Reload settings.")
        if body.action == "enable" and not independent:
            independent = True
            cursor.execute("""
                UPDATE corrections SET independent=true,version=version+1
                WHERE workspace_id=%s AND NOT independent AND status IN ('queued','ready','pending')
            """, (workspace,))
        elif body.action == "request_disable" and independent and not pending:
            pending = actor
        elif body.action == "approve_disable" and pending:
            if pending == actor:
                raise HTTPException(403, "A different workspace admin must approve")
            if not cursor.execute("""
                SELECT 1 FROM console_memberships WHERE workspace_id=%s AND subject=%s AND role='admin'
            """, (workspace,pending)).fetchone():
                raise HTTPException(409, "Requester no longer has access. Cancel the request.")
            independent, pending = False, None
        elif body.action == "cancel_disable" and pending:
            pending = None
        else:
            raise HTTPException(409, "Invalid policy transition")
        cursor.execute("""
            UPDATE correction_policy SET independent=%s,pending_disable_by=%s,version=version+1 WHERE workspace_id=%s
        """, (independent,pending,workspace))
        return audit(cursor, body, actor, operation, digest, body.action,
                     {"version":body.version+1,"independent":independent,"pending_disable_by":pending})


def create(cursor, body, actor, rule, source, reverse=None):
    if (body.start > body.end or (body.end-body.start).days >= 31 or body.end >= datetime.now(timezone.utc).date()
            or not body.reason.strip() or not body.source.strip()):
        raise HTTPException(422, "Choose up to 31 closed UTC days and document the historical rate")
    cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 4))", (source["scope_id"],))
    identifier = uuid4()
    cursor.execute("""
        INSERT INTO corrections(id,workspace_id,project_id,issue_id,actor,status,independent,
            provider,scope_id,start_day,end_day,model,tier,component,long_context,rate_usd_per_million,
            reason,rate_source,calculator,reversal_of)
        VALUES (%s,%s,%s,%s,%s,'queued',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """, (identifier,body.workspace,body.project,body.issue_id,actor,rule["independent"],
          source["provider"],source["scope_id"],body.start,body.end,body.model,body.tier,body.component,
          body.long_context,body.rate,body.reason,body.source,ENGINE,reverse))
    day = body.start
    while day <= body.end:
        key = (body.project,source["provider"],source["scope_id"],day)
        selected = billing_revision(cursor, *key)
        if (not selected or not selected["comparison_id"] or not selected["ready"] or selected["amount_usd"] is None
                or (reverse and not cursor.execute("""
                    SELECT 1 FROM correction_days WHERE correction_id=%s AND day_utc=%s AND published_revision=%s
                """, (reverse,day,int(selected["ledger_revision"]))).fetchone())):
            raise HTTPException(409, "A current comparable ledger is required for every selected day")
        choice = cursor.execute("""
            SELECT id FROM billing_source_selections WHERE (project_id,provider,scope_id)=(%s,%s,%s)
            AND effective_from<=%s ORDER BY effective_from DESC,id DESC LIMIT 1
        """, key).fetchone()
        cursor.execute("INSERT INTO correction_days(correction_id,day_utc,comparison_id,selection_id) VALUES (%s,%s,%s,%s)",
                       (identifier,day,int(selected["comparison_id"]),choice["id"] if choice else 0))
        day += timedelta(days=1)
    return identifier


@router.post("/corrections")
def propose(request: Request, body: Proposal, operation: IdempotencyKey):
    with scoped_cursor(request, body.workspace, body.project, writable=True, finance=True) as (cursor, scope, actor):
        rule,digest,previous = start(cursor,request,scope,actor,body,operation,"create")
        if previous:
            return response(previous["detail"])
        issue = cursor.execute("""
            SELECT e.snapshot FROM spend_issues i JOIN issue_evidence e ON e.issue_id=i.id
            WHERE i.workspace_id=%s AND i.project_id=%s AND i.id=%s AND i.status='open' AND e.kind='billing_gap'
        """, (body.workspace,body.project,body.issue_id)).fetchone()
        if not issue:
            raise HTTPException(404, "Open a scoped billing dispute first")
        day = issue["snapshot"]["billing_day"]
        if not body.start <= date.fromisoformat(day["day_utc"]) <= body.end:
            raise HTTPException(422, "Include the disputed day")
        identifier = create(cursor, body, actor, rule, day)
        return audit(cursor,body,actor,operation,digest,"preview",{"id":str(identifier),"status":"queued"},identifier)


def get_draft(cursor, workspace, project, identifier, *, lock=False):
    row = cursor.execute("""
        SELECT * FROM corrections WHERE workspace_id=%s AND project_id=%s AND id=%s
    """ + (" FOR UPDATE" if lock else ""), (workspace,project,identifier)).fetchone()
    if not row:
        raise HTTPException(404, "Unknown correction")
    return row


@router.get("/corrections")
def list_drafts(request: Request, workspace: str = Query("", max_length=128),
                project: str = Query("", max_length=128), issue_id: UUID | None = None):
    if not pilot_mode() and request.query_params.get("demo") == "1":
        return response(demo_corrections())
    if issue_id is not None:
        if not workspace or not project:
            raise HTTPException(422, "Workspace and project are required")
        with scoped_cursor(request, workspace, project, finance=True) as (cursor, scope, _):
            admin(scope)
            return response(cursor.execute("""
                SELECT id,status,model,created_at FROM corrections
                WHERE workspace_id=%s AND project_id=%s AND issue_id=%s ORDER BY created_at DESC LIMIT 100
            """, (workspace,project,issue_id)).fetchall())
    from os import environ
    from .console_data import can_select

    def listed(cursor, scope):
        rows = cursor.execute("""
            SELECT id::text AS id, issue_id::text AS issue_id, status, model, created_at, actor
            FROM corrections
            WHERE workspace_id=%s AND project_id=%s
            ORDER BY created_at DESC LIMIT 100
        """, (scope["workspace_id"], scope["project_id"])).fetchall()
        return response({"status": "ok", "available": True, "corrections": rows, "scope": scope})

    with scoped_cursor(request, workspace, project) as (cursor, scope, _):
        if can_select(cursor, "corrections"):
            return listed(cursor, scope)
        role = scope["role"]
        fallback_scope = scope
    if role == "admin" and finance_mode() and environ.get("LWS_FINANCE_DATABASE_URL"):
        with scoped_cursor(request, workspace, project, finance=True) as (cursor, scope, _):
            admin(scope)
            return listed(cursor, scope)
    return response({"status": "ok", "available": False, "corrections": [], "scope": fallback_scope})


@router.get("/corrections/{identifier}")
def inspect(request: Request, identifier: UUID, workspace: Identifier, project: Identifier,
            offset: int = 0):
    if not 0 <= offset <= 10_000_000:
        raise HTTPException(422, "Invalid offset")
    with scoped_cursor(request, workspace, project, finance=True) as (cursor, scope, actor):
        admin(scope)
        draft = get_draft(cursor,workspace,project,identifier)
        if draft["status"] in ("ready","pending") and not current(cursor,draft):
            draft["status"] = "stale"
        summary = cursor.execute("""
            SELECT d.day_utc,r.customer,r.feature,d.outcome,count(*) AS attempts,
                   sum(d.before_pico)*0.000000000001 AS before_usd,
                   sum(d.after_pico)*0.000000000001 AS after_usd,
                   sum(d.after_pico-d.before_pico)*0.000000000001 AS delta_usd
            FROM correction_changes d JOIN requests r ON (r.start_day_utc,r.attempt_id)=(d.day_utc,d.attempt_id)
            WHERE d.correction_id=%s GROUP BY 1,2,3,4 ORDER BY 1,2,3,4 LIMIT 501
        """, (identifier,)).fetchall()
        changes = cursor.execute("""
            SELECT day_utc,attempt_id,outcome,before_pico::text,after_pico::text,before_evidence,after_evidence,
                   old_version,new_version FROM correction_changes
            WHERE correction_id=%s ORDER BY day_utc,attempt_id LIMIT 101 OFFSET %s
        """, (identifier,offset)).fetchall()
        for row in changes:
            for key in ("before_evidence","after_evidence"):
                for charge in (row[key] or {}).get("charges", []):
                    for field in ("cost_pico_usd","tokens","rate_pico_usd_per_token"):
                        charge[field] = str(charge[field])
        reports = days(cursor, draft)
        for row in reports:
            impact = cursor.execute("""
                SELECT coalesce(sum(c.after_pico-c.before_pico),0)*0.000000000001 AS delta,
                    coalesce(sum(c.after_pico-c.before_pico) FILTER (WHERE r.customer='unattributed'),0)
                      *0.000000000001 AS untagged,
                    count(*) FILTER (WHERE outcome='changed') AS changed,
                    count(*) FILTER (WHERE outcome='unchanged') AS unchanged,
                    count(*) FILTER (WHERE outcome='unresolved') AS unresolved
                FROM correction_changes c JOIN requests r ON (r.start_day_utc,r.attempt_id)=(c.day_utc,c.attempt_id)
                WHERE correction_id=%s AND day_utc=%s
            """, (identifier,row["day_utc"])).fetchone()
            row.update(impact)
            if row["ledger_usd"] is not None:
                with localcontext() as context:
                    context.prec = 128
                    row["proposed_usd"] = row["ledger_usd"] + impact["delta"]
                    row["proposed_difference_usd"] = row["billed_usd"] - row["proposed_usd"]
                    row["proposed_unattributed_usd"] = row["ledger_unattributed_usd"] + impact["untagged"]
            primary = billing_revision(cursor,project,draft["provider"],draft["scope_id"],row["day_utc"])
            row["current_bill_usd"] = primary["amount_usd"] if primary else None
        history = cursor.execute("""
            SELECT actor,action,detail,happened_at FROM finance_events WHERE correction_id=%s ORDER BY happened_at
        """, (identifier,)).fetchall()
        return response({"draft":draft,"days":reports,"groups":summary[:500],"groups_truncated":len(summary)>500,
                         "attempts":changes[:100],"next":offset+100 if len(changes)>100 else None,
                         "author":actor==draft["actor"],"history":history})


@router.post("/corrections/{identifier}/actions")
def action(request: Request, identifier: UUID, body: Action, operation: IdempotencyKey):
    with scoped_cursor(request, body.workspace, body.project, writable=True, finance=True) as (cursor, scope, actor):
        rule,digest,previous = start(cursor,request,scope,actor,body,operation,identifier)
        if previous:
            return response(previous["detail"])
        draft = get_draft(cursor,body.workspace,body.project,identifier,lock=True)
        if draft["version"] != body.version or draft["preview_digest"] != body.digest:
            raise HTTPException(409, "Reload the exact correction preview")
        strict = draft["independent"] or rule["independent"]
        result = {"id":str(identifier), "digest":body.digest, "policy_version":rule["version"]}
        if body.action == "reverse":
            if draft["status"] != "published" or not body.reason.strip():
                raise HTTPException(409, "Reversal needs a publication and reason")
            if cursor.execute("""
                SELECT 1 FROM corrections WHERE reversal_of=%s AND status NOT IN ('stale','failed','rejected')
            """, (identifier,)).fetchone():
                raise HTTPException(409, "A reversal already exists")
            proposal = Proposal(workspace=body.workspace,project=body.project,issue_id=draft["issue_id"],
                                start=draft["start_day"],end=draft["end_day"],model=draft["model"],tier=draft["tier"],
                                component=draft["component"],long_context=draft["long_context"],
                                rate=draft["rate_usd_per_million"],source=draft["rate_source"],reason=body.reason)
            reversal = create(cursor,proposal,actor,rule,draft,reverse=identifier)
            result.update(id=str(reversal),status="queued",reversal_of=str(identifier))
            return audit(cursor,body,actor,operation,digest,"reverse",result,reversal)
        if draft["status"] not in ("ready","pending") and not (draft["status"] == "stale" and body.action == "reject"):
            raise HTTPException(409, "Preview is no longer actionable")
        if body.action == "reject":
            if not body.reason.strip():
                raise HTTPException(422, "Record a rejection reason")
            result.update(status="rejected",reason=body.reason)
        else:
            if not current(cursor,draft,lock=True) or preview_hash(cursor,draft) != body.digest:
                raise HTTPException(409, "Inputs changed. Create a fresh preview.")
            if not cursor.execute("""
                SELECT 1 FROM correction_changes WHERE correction_id=%s AND outcome='changed' LIMIT 1
            """, (identifier,)).fetchone():
                raise HTTPException(409, "No reproducible price changes")
            if body.action == "submit":
                if draft["actor"] != actor or draft["status"] != "ready" or not strict:
                    raise HTTPException(403, "Only the author may submit a two-person preview")
                result.update(status="pending")
            else:
                if strict:
                    if body.action != "approve" or draft["status"] != "pending" or actor == draft["actor"]:
                        raise HTTPException(403, "A different workspace admin must approve the submitted preview")
                elif body.action != "publish" or draft["status"] != "ready":
                    raise HTTPException(409, "Invalid publication state")
                try:
                    result.update(status="published",revisions=publish(cursor,draft))
                except ValueError:
                    raise HTTPException(409, "Ledger changed during publication") from None
        cursor.execute("UPDATE corrections SET status=%s,version=version+1 WHERE id=%s", (result["status"],identifier))
        result["version"] = body.version+1
        return audit(cursor,body,actor,operation,digest,body.action,result,identifier)
