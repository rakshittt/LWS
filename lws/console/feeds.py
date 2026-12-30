"""Local feed activity, token issue, and forward-only accounting cutovers."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import re
import secrets

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from typing import Literal

from .access import scoped_cursor
from .billing import Identifier, Target, authorize, response

router = APIRouter(prefix="/api/feeds")
FEED_ID = re.compile(r"^[A-Za-z0-9_-]{2,64}$")


def health(cursor, project):
    return cursor.execute("""
        SELECT * FROM reporting_feed_health WHERE project_id=%s ORDER BY provider, scope_id, id
    """, (project,)).fetchall()


def collector_origin():
    return os.environ.get("LWS_COLLECTOR_ORIGIN", "").strip().rstrip("/")


def reporting_setup():
    origin = collector_origin()
    return {
        "collector_origin": origin,
        "reporting_enabled": bool(origin),
        "sdk": {
            "python": "/sdk/python/lws.py",
            "records": "/sdk/python/import_records.py",
            "typescript": "/sdk/typescript/lws.ts",
        },
    }


def new_feed_token():
    return secrets.token_urlsafe(32)


def token_digest(token):
    return sha256(token.encode()).hexdigest()


@router.get("")
def list_feeds(request: Request, workspace: Identifier, project: Identifier):
    with scoped_cursor(request, workspace, project) as (cursor, scope, _):
        return response({"feeds": health(cursor, scope["project_id"]), "coverage": "unverified", **reporting_setup()})


class Activation(BaseModel, extra="forbid"):
    workspace: Identifier
    project: Identifier
    effective_at: datetime


class FeedCreate(BaseModel, extra="forbid"):
    workspace: Identifier
    project: Identifier
    provider: Literal["openai", "anthropic"]
    scope_id: str = Field(min_length=1, max_length=140)
    kind: Literal["sdk", "records"] = "sdk"
    feed_id: str = Field("", max_length=64)


class FeedRotate(BaseModel, extra="forbid"):
    workspace: Identifier
    project: Identifier


def require_reporting():
    if not collector_origin():
        raise HTTPException(503, "Reporting is not enabled yet")


def issue_feed(cursor, project, feed_id, provider, scope_id, kind, token):
    digest = token_digest(token)
    saved = cursor.execute("""
        INSERT INTO reporting_feeds (id, project_id, provider, scope_id, kind, token_sha256)
        VALUES (%s,%s,%s,%s,%s,%s)
        ON CONFLICT DO NOTHING
        RETURNING id, project_id, provider, scope_id, kind
    """, (feed_id, project, provider, scope_id, kind, digest)).fetchone()
    if not saved:
        raise HTTPException(409, "Feed already exists")
    return saved


@router.post("")
def create_feed(request: Request, body: FeedCreate):
    require_reporting()
    feed_id = body.feed_id.strip() or ("feed-" + secrets.token_hex(4))
    if not FEED_ID.fullmatch(feed_id):
        raise HTTPException(422, "Use 2-64 letters, numbers, underscores or hyphens for the feed ID")
    with scoped_cursor(request, body.workspace, body.project, writable=True, billing=True) as (cursor, scope, _):
        authorize(request, cursor, scope, Target(
            workspace=body.workspace, project=body.project, provider=body.provider, scope_id=body.scope_id,
        ))
        token = new_feed_token()
        saved = issue_feed(cursor, scope["project_id"], feed_id, body.provider, body.scope_id, body.kind, token)
        return response({**saved, "token": token, **reporting_setup()})


@router.post("/{feed_id}/rotate")
def rotate_feed(request: Request, feed_id: str, body: FeedRotate):
    require_reporting()
    if not FEED_ID.fullmatch(feed_id):
        raise HTTPException(404, "Unknown feed")
    with scoped_cursor(request, body.workspace, body.project, writable=True, billing=True) as (cursor, scope, _):
        feed = cursor.execute("""
            SELECT provider, scope_id, kind FROM reporting_feeds WHERE project_id=%s AND id=%s
        """, (scope["project_id"], feed_id)).fetchone()
        if not feed:
            raise HTTPException(404, "Unknown feed")
        authorize(request, cursor, scope, Target(
            workspace=body.workspace, project=body.project, provider=feed["provider"], scope_id=feed["scope_id"],
        ))
        token = new_feed_token()
        updated = cursor.execute("""
            UPDATE reporting_feeds SET token_sha256=%s WHERE project_id=%s AND id=%s
            RETURNING id, project_id, provider, scope_id, kind
        """, (token_digest(token), scope["project_id"], feed_id)).fetchone()
        return response({**updated, "token": token, **reporting_setup()})


@router.post("/{feed_id}/activate")
def activate(request: Request, feed_id: str, change: Activation):
    when = change.effective_at
    if when.utcoffset() != timedelta(0) or when < datetime.now(timezone.utc):
        raise HTTPException(422, "Choose a future UTC cutover")
    with scoped_cursor(request, change.workspace, change.project, writable=True, billing=True) as (cursor, scope, subject):
        feed = cursor.execute("""
            SELECT provider, scope_id FROM reporting_feeds WHERE project_id=%s AND id=%s
        """, (change.project, feed_id)).fetchone()
        if not feed:
            raise HTTPException(404, "Unknown feed")
        billing = authorize(request, cursor, scope, Target(workspace=change.workspace, project=change.project, **feed))
        key = (change.project, billing.provider, billing.scope_id)
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 4))", (billing.scope_id,))
        current = cursor.execute("""
            SELECT feed_id, effective_at FROM reporting_cutovers
            WHERE (project_id,provider,scope_id)=(%s,%s,%s) ORDER BY effective_at DESC LIMIT 1
        """, key).fetchone()
        if current and (current["effective_at"] >= when or current["feed_id"] == feed_id):
            raise HTTPException(409, "Choose a different feed after the last scheduled cutover")
        if not current:
            first = when.date() + timedelta(days=when.time() != datetime.min.time())
            if not cursor.execute("""
                INSERT INTO reconciliation_ledger_scopes (provider,scope_id,provider_account,effective_from_utc)
                VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING scope_id
            """, (billing.provider, billing.scope_id, "direct:" + billing.scope_id, first)).fetchone():
                raise HTTPException(409, "An existing ledger already owns this scope")
        saved = cursor.execute("""
            INSERT INTO reporting_cutovers (project_id,provider,scope_id,feed_id,effective_at,selected_by)
            SELECT %s,%s,%s,%s,%s,%s WHERE %s > clock_timestamp() RETURNING effective_at
        """, (*key, feed_id, when, subject, when)).fetchone()
        if not saved:
            raise HTTPException(409, "Cutover time has passed")
        return response(saved)
