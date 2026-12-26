"""Resolve console identity from SaaS session or identity proxy."""

import os
from contextlib import contextmanager
from hmac import compare_digest

from fastapi import HTTPException
from psycopg import Error as PostgresError
from psycopg.rows import dict_row

from lws.db import connect

from .saas import finance_mode, pilot_mode, saas_database_url, saas_mode
from .session_auth import current_account, require_csrf


ISSUE_ROLES = {"investigator", "admin"}


def proxy_subject(request):
    expected = os.environ.get("LWS_DASHBOARD_PROXY_TOKEN", "")
    if len(expected) < 32:
        raise HTTPException(503, "Identity proxy is not configured")
    tokens = request.headers.getlist("x-lws-proxy-token")
    subjects = request.headers.getlist("x-lws-subject")
    if (len(tokens) != 1 or not compare_digest(tokens[0].encode(), expected.encode())
            or len(subjects) != 1 or not 1 <= len(subjects[0]) <= 255
            or any(not 33 <= ord(char) <= 126 or char == "," for char in subjects[0])):
        raise HTTPException(401, "Sign in through the workspace identity proxy")
    return subjects[0]


def request_subject(request):
    if saas_mode():
        account = current_account(request)
        if account:
            return account["subject"]
        raise HTTPException(401, "Sign in required")
    return proxy_subject(request)


def project_scope(cursor, subject, workspace, project):
    choices = cursor.execute("""
        SELECT w.id AS workspace_id, w.name AS workspace_name, p.id AS project_id,
               p.name AS project_name, m.role
        FROM console_memberships m
        JOIN console_workspaces w ON w.id = m.workspace_id
        JOIN console_projects p ON p.workspace_id = w.id
        LEFT JOIN console_project_access a ON (a.workspace_id, a.subject, a.project_id) = (w.id, m.subject, p.id)
        WHERE m.subject = %s AND (m.role = 'admin' OR a.project_id IS NOT NULL)
        ORDER BY w.id, p.id
    """, (subject,)).fetchall()
    selected = next((row for row in choices if (not workspace or row["workspace_id"] == workspace)
                     and (not project or row["project_id"] == project)), None)
    if selected is None:
        raise HTTPException(403, "Workspace or project access denied")
    return selected | {"projects": choices}


@contextmanager
def scoped_cursor(request, workspace, project, *, writable=False, billing=False, finance=False):
    subject = request_subject(request)
    if pilot_mode() and writable and request.method != "GET":
        require_csrf(request)
    if finance:
        if not finance_mode():
            raise HTTPException(403, "Self-hosted finance access required")
        dsn = os.environ.get("LWS_FINANCE_DATABASE_URL")
    elif billing:
        if not finance_mode() or not writable:
            raise HTTPException(403, "Local billing administration required")
        dsn = os.environ.get("LWS_BILLING_DATABASE_URL")
    elif pilot_mode():
        dsn = os.environ.get("LWS_ISSUES_DATABASE_URL" if writable else "LWS_DASHBOARD_DATABASE_URL")
    elif saas_mode() and not writable:
        dsn = saas_database_url() or os.environ.get("LWS_DASHBOARD_DATABASE_URL")
    elif writable:
        dsn = os.environ.get("LWS_ISSUES_DATABASE_URL") or (
            saas_database_url() if saas_mode() else None
        )
    else:
        dsn = os.environ.get("LWS_DASHBOARD_DATABASE_URL")
    if not dsn:
        raise HTTPException(503, "Workspace connection is not configured")
    try:
        with connect(dsn) as db, db.transaction(), db.cursor(row_factory=dict_row) as cursor:
            if not writable:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '4s'")
            scope = project_scope(cursor, subject, workspace, project)
            yield cursor, scope, subject
    except PostgresError:
        raise HTTPException(503, "Workspace data is unavailable") from None


def issue_write_enabled(scope):
    if saas_mode() and not pilot_mode():
        return scope["role"] in ISSUE_ROLES
    return scope["role"] in ISSUE_ROLES and bool(os.environ.get("LWS_ISSUES_DATABASE_URL"))
