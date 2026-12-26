"""Local feed activity and forward-only accounting cutovers."""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .access import scoped_cursor
from .billing import Identifier, Target, authorize, response

router = APIRouter(prefix="/api/feeds")


def health(cursor, project):
    return cursor.execute("""
        SELECT * FROM reporting_feed_health WHERE project_id=%s ORDER BY provider, scope_id, id
    """, (project,)).fetchall()


@router.get("")
def list_feeds(request: Request, workspace: Identifier, project: Identifier):
    with scoped_cursor(request, workspace, project) as (cursor, scope, _):
        return response({"feeds": health(cursor, scope["project_id"]), "coverage": "unverified"})


class Activation(BaseModel, extra="forbid"):
    workspace: Identifier
    project: Identifier
    effective_at: datetime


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
