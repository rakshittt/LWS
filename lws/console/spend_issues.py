"""Scoped issue actions and append-only evidence and history."""

import os
from datetime import date, datetime, timezone
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .access import ISSUE_ROLES, issue_write_enabled, scoped_cursor
from .demo_data import demo_issues
from .investigation import Windows
from .saas import finance_mode, pilot_mode
from .issue_evidence import evidence_digest, json_payload, snapshot_billing, snapshot_spend


router = APIRouter(prefix="/api/issues")
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
SCOPE_WHERE = "workspace_id = %s AND project_id = %s"
ISSUE_COLUMNS = "id, title, created_by, owner_subject, status, version, created_at, updated_at, resolved_at"
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160, pattern=r"^[^\x00-\x1f\x7f]+$")]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]+$")]


class ProjectQuery(BaseModel):
    workspace: str = Field("", max_length=128)
    project: str = Field("", max_length=128)


class InboxQuery(ProjectQuery):
    status: Literal["all", "open", "resolved"] = "all"
    after: str = Field("", max_length=72)


class SpendSource(BaseModel):
    kind: Literal["spend_comparison"]
    provider: str = Field("all", pattern=r"^[a-z][a-z0-9-]{0,47}$")
    dimension: Literal["customer", "feature", "model", "team", "env", "provider", "run_id", "endpoint", "modality"] = "customer"
    current_end: date
    previous_end: date
    window_days: int = Field(ge=1, le=31)
    customer: str = Field("", max_length=128)
    feature: str = Field("", max_length=128)
    env: str = Field("", max_length=128)
    team: str = Field("", max_length=128)
    model: str = Field("", max_length=200)
    run_id: str = Field("", max_length=128)
    endpoint: str = Field("", max_length=200)
    modality: str = Field("", max_length=64)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    contributor: str | None = Field(None, max_length=200)

    def tags(self):
        return {key: getattr(self, key) for key in ("customer", "feature", "env", "team", "model", "run_id", "endpoint", "modality")}


class BillingSource(BaseModel):
    kind: Literal["billing_gap"]
    provider: Literal["openai", "anthropic"]
    scope_id: str = Field(min_length=1, max_length=135)
    day: date
    run_id: int = Field(ge=1, le=2**63 - 1)
    pinned: bool = False
    finding: Literal["gap", "source", "price", "coverage"] = "gap"
    comparison_id: int | None = Field(None, ge=1, le=2**63-1)
    coverage_check_id: int | None = Field(None, ge=1, le=2**63-1)
    api_run_id: int | None = Field(None, ge=1, le=2**63-1)
    csv_run_id: int | None = Field(None, ge=1, le=2**63-1)


class NewIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Title
    source: Annotated[SpendSource | BillingSource, Field(discriminator="kind")]


class IssueAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, le=2**31 - 2, strict=True)


class Assignment(IssueAction):
    action: Literal["assign"]
    owner: str | None = Field(None, min_length=1, max_length=255, pattern=r"^[!-~]+$")


class MessageAction(IssueAction):
    action: Literal["note", "resolve", "reopen"]
    note: Note


Command = Annotated[Assignment | MessageAction, Field(discriminator="action")]
IdempotencyKey = Annotated[UUID, Header(alias="Idempotency-Key")]
ProjectOptions = Annotated[ProjectQuery, Query()]


def respond(payload, *, status=200, headers=NO_STORE):
    return JSONResponse(json_payload(payload), status_code=status, headers=headers)


def scope_args(scope):
    return scope["workspace_id"], scope["project_id"]


def require_writer(scope):
    if scope["role"] not in ISSUE_ROLES:
        raise HTTPException(403, "Investigator access required")


def cursor_key(value):
    if value:
        try:
            timestamp, _, issue = value.partition("/")
            timestamp = datetime.fromisoformat(timestamp)
            if timestamp.tzinfo is None:
                raise ValueError
            return timestamp, UUID(issue)
        except ValueError:
            raise HTTPException(422, "Invalid issue cursor") from None
    return None


def owners(cursor, scope):
    return [row["subject"] for row in cursor.execute("""
        SELECT m.subject FROM console_memberships m
        LEFT JOIN console_project_access a
          ON (a.workspace_id, a.subject, a.project_id) = (m.workspace_id, m.subject, %s)
        WHERE m.workspace_id = %s AND (m.role = 'admin' OR (m.role = 'investigator' AND a.subject IS NOT NULL))
        ORDER BY m.subject
    """, (scope["project_id"], scope["workspace_id"])).fetchall()]


def get_issue(cursor, scope, issue_id, *, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    issue = cursor.execute(
        f"SELECT {ISSUE_COLUMNS} FROM spend_issues WHERE {SCOPE_WHERE} AND id = %s" + suffix,
        (*scope_args(scope), issue_id),
    ).fetchone()
    if issue is None:
        raise HTTPException(404, "Issue not found in this project")
    return issue


def issue_details(cursor, scope, issue_id):
    issue = get_issue(cursor, scope, issue_id)
    evidence = cursor.execute("SELECT kind, captured_at, sha256, snapshot FROM issue_evidence WHERE issue_id = %s",
                              (issue_id,)).fetchone()
    history = cursor.execute(f"""
        SELECT version, actor, kind, detail, happened_at FROM issue_events
        WHERE {SCOPE_WHERE} AND issue_id = %s ORDER BY version
    """, (*scope_args(scope), issue_id)).fetchall()
    return {"issue": issue, "evidence": evidence, "history": history}


def replay_action(cursor, scope, actor, key, digest):
    lock = evidence_digest([*scope_args(scope), actor, key])
    cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock,))
    previous = cursor.execute(f"""
        SELECT issue_id, version, operation_sha256 FROM issue_events
        WHERE {SCOPE_WHERE} AND actor = %s AND operation_id = %s
    """, (*scope_args(scope), actor, key)).fetchone()
    if previous is None:
        return None
    if previous["operation_sha256"] != digest:
        raise HTTPException(409, "Idempotency key was already used for a different action")
    return {"id": previous["issue_id"], "version": previous["version"]}


def append_event(cursor, scope, issue, version, actor, key, digest, kind, detail):
    cursor.execute("""
        INSERT INTO issue_events
            (workspace_id, project_id, issue_id, version, actor, operation_id, operation_sha256, kind, detail)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
    """, (*scope_args(scope), issue, version, actor, key, digest, kind, Jsonb(detail)))


@router.get("")
def inbox(request: Request, options: Annotated[InboxQuery, Query()]):
    after = cursor_key(options.after)
    if not pilot_mode() and request.query_params.get("demo") == "1":
        return respond(demo_issues())
    with scoped_cursor(request, options.workspace, options.project) as (cursor, scope, _):
        where = SCOPE_WHERE
        args = scope_args(scope)
        if options.status != "all":
            where += " AND status = %s"
            args += (options.status,)
        if after:
            where += " AND (updated_at, id) < (%s, %s)"
            args += after
        rows = cursor.execute(f"""
            SELECT {ISSUE_COLUMNS}, (SELECT kind FROM issue_evidence WHERE issue_id = spend_issues.id) AS kind
            FROM spend_issues WHERE {where} ORDER BY updated_at DESC, id DESC LIMIT 51
        """, args).fetchall()
    next_page = f"{rows[49]['updated_at'].isoformat()}/{rows[49]['id']}" if len(rows) > 50 else None
    return respond({"status": "ok", "scope": scope, "issues": rows[:50], "next_page": next_page})


@router.get("/{issue_id}")
def issue_detail(request: Request, issue_id: UUID, options: ProjectOptions):
    with scoped_cursor(request, options.workspace, options.project) as (cursor, scope, _):
        data = issue_details(cursor, scope, issue_id)
        can_write = issue_write_enabled(scope)
        data.update(status="ok", scope=scope, can_write=can_write,
                    corrections=scope["role"] == "admin" and finance_mode() and bool(os.getenv("LWS_FINANCE_DATABASE_URL")),
                    owners=owners(cursor, scope) if can_write else [],
                    can_export=bool(os.environ.get("LWS_ISSUES_DATABASE_URL")))
    return respond(data)


@router.post("")
def create_issue(request: Request, body: NewIssue, key: IdempotencyKey, options: ProjectOptions):
    digest = evidence_digest(body)
    with scoped_cursor(request, options.workspace, options.project, writable=True) as (cursor, scope, actor):
        require_writer(scope)
        previous = replay_action(cursor, scope, actor, key, digest)
        if previous is not None:
            return respond(previous, status=201)
        source = body.source
        with scoped_cursor(request, *scope_args(scope)) as (reader, read_scope, _):
            require_writer(read_scope)
            if isinstance(source, SpendSource):
                try:
                    windows = Windows.build(datetime.now(timezone.utc).date(), source.window_days,
                                            source.current_end, source.previous_end)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
                snapshot = snapshot_spend(reader, scope["project_id"], source, windows)
            else:
                snapshot = snapshot_billing(reader, scope["project_id"], source)
        issue_id = uuid4()
        cursor.execute("INSERT INTO spend_issues (id, workspace_id, project_id, title, created_by) VALUES (%s, %s, %s, %s, %s)",
                       (issue_id, *scope_args(scope), body.title, actor))
        cursor.execute("INSERT INTO issue_evidence (issue_id, kind, sha256, snapshot) VALUES (%s, %s, %s, %s)",
                       (issue_id, source.kind, evidence_digest(snapshot), Jsonb(json_payload(snapshot))))
        append_event(cursor, scope, issue_id, 1, actor, key, digest, "created", {})
    return respond({"id": issue_id, "version": 1}, status=201)


def apply_action(cursor, scope, issue, body):
    status, owner, resolved_at = issue["status"], issue["owner_subject"], issue["resolved_at"]
    if body.expected_version != issue["version"]:
        raise HTTPException(409, "Someone updated this issue. Refresh it before applying your action.")
    if isinstance(body, Assignment):
        if body.owner is not None and body.owner not in owners(cursor, scope):
            raise HTTPException(422, "Select an investigator or admin with access to this project")
        if body.owner == owner:
            raise HTTPException(409, "That assignment is already current")
        owner, kind, detail = body.owner, "assigned", {"from": owner, "to": body.owner}
    else:
        kind, detail = "noted", {"note": body.note}
        if body.action == "resolve":
            if status != "open":
                raise HTTPException(409, "Only an open issue can be resolved")
            status, kind, resolved_at = "resolved", "resolved", datetime.now(timezone.utc)
        if body.action == "reopen":
            if status != "resolved":
                raise HTTPException(409, "Only a resolved issue can be reopened")
            status, kind, resolved_at = "open", "reopened", None
    version = issue["version"] + 1
    cursor.execute(f"""
        UPDATE spend_issues SET status = %s, owner_subject = %s, resolved_at = %s,
                                updated_at = clock_timestamp(), version = %s
        WHERE {SCOPE_WHERE} AND id = %s
    """, (status, owner, resolved_at, version, *scope_args(scope), issue["id"]))
    return version, kind, detail


@router.post("/{issue_id}/actions")
def update_issue(request: Request, issue_id: UUID, body: Command, key: IdempotencyKey, options: ProjectOptions):
    digest = evidence_digest({"issue": issue_id, "action": body})
    with scoped_cursor(request, options.workspace, options.project, writable=True) as (cursor, scope, actor):
        require_writer(scope)
        previous = replay_action(cursor, scope, actor, key, digest)
        if previous is not None:
            return respond(previous)
        issue = get_issue(cursor, scope, issue_id, lock=True)
        version, kind, detail = apply_action(cursor, scope, issue, body)
        append_event(cursor, scope, issue_id, version, actor, key, digest, kind, detail)
    return respond({"id": issue_id, "version": version})


@router.get("/{issue_id}/export")
def export_issue(request: Request, issue_id: UUID, options: ProjectOptions):
    with scoped_cursor(request, options.workspace, options.project) as (cursor, scope, actor):
        data = issue_details(cursor, scope, issue_id)
    with scoped_cursor(request, *scope_args(scope), writable=True) as (cursor, _, _):
        cursor.execute("""
            INSERT INTO issue_exports (id, workspace_id, project_id, issue_id, version, actor)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (uuid4(), *scope_args(scope), issue_id, data["issue"]["version"], actor))
    data.update(schema_version=1, workspace_id=scope["workspace_id"], project_id=scope["project_id"])
    return respond(data, headers={**NO_STORE, "Content-Disposition": f'attachment; filename="lws-issue-{issue_id}.json"'})
