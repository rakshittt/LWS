"""SaaS accounts, BYOK vault, and gateway API key minting."""

from __future__ import annotations

import os
import re
import secrets
from contextlib import contextmanager

from fastapi import HTTPException
from psycopg import Error as PostgresError
from psycopg.rows import dict_row

from lws.db import connect

from . import cache_bust
from .crypto_box import api_key_digest, credentials_key, encrypt_secret, password_hash, password_verify

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,47}$")


def pilot_mode() -> bool:
    return os.environ.get("LWS_MODE", "").lower() == "pilot"


def finance_mode() -> bool:
    return pilot_mode() or not saas_mode()


def saas_mode() -> bool:
    return os.environ.get("LWS_MODE", "dev").lower() in {"saas", "cloud", "hosted", "pilot"}


def saas_database_url() -> str:
    if pilot_mode():
        return (
            os.environ.get("LWS_SAAS_DATABASE_URL")
            or os.environ.get("DATABASE_URL")
            or ""
        )
    return (
        os.environ.get("LWS_SAAS_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or os.environ.get("LWS_DASHBOARD_DATABASE_URL")
        or ""
    )


def saas_database_missing_message() -> str:
    if pilot_mode():
        return "SaaS database is not configured. Set LWS_SAAS_DATABASE_URL or DATABASE_URL."
    return "SaaS database is not configured. Set DATABASE_URL or LWS_SAAS_DATABASE_URL."


@contextmanager
def saas_db(*, writable=True):
    dsn = saas_database_url()
    if not dsn:
        print(saas_database_missing_message(), flush=True)
        raise HTTPException(503, saas_database_missing_message())
    try:
        with connect(dsn) as db, db.transaction(), db.cursor(row_factory=dict_row) as cursor:
            if not writable:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cursor.execute("SET LOCAL statement_timeout = '8s'")
            yield cursor
    except PostgresError as exc:
        print(f"SaaS database is unavailable ({exc.__class__.__name__})", flush=True)
        raise HTTPException(503, "SaaS database is unavailable") from exc


def _slug(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


def create_account(email: str, password: str, invite: str = "") -> dict:
    email = email.strip().lower()
    if not EMAIL_RE.match(email) or len(email) > 254:
        raise HTTPException(400, "Enter a valid email address")
    if not 10 <= len(password) <= 200:
        raise HTTPException(400, "Password must be 10–200 characters")
    account_id = _slug("acct")
    workspace_id = _slug("ws")
    project_id = _slug("proj")
    subject = f"account:{account_id}"
    with saas_db() as cursor:
        role = "admin"
        if pilot_mode():
            invitation = cursor.execute("""
                UPDATE pilot_invitations SET redeemed_at=clock_timestamp()
                WHERE email=%s AND code_sha256=%s AND redeemed_at IS NULL AND expires_at > clock_timestamp()
                RETURNING workspace_id,project_id,role
            """, (email, api_key_digest(invite.strip()))).fetchone()
            if not invitation:
                raise HTTPException(403, "Check the invitation code and email or request a new invitation.")
            workspace_id, project_id, role = (invitation[k] for k in ("workspace_id", "project_id", "role"))
        if cursor.execute("SELECT 1 FROM accounts WHERE email = %s", (email,)).fetchone():
            raise HTTPException(409, "An account with that email already exists")
        cursor.execute(
            "INSERT INTO accounts (id, email, password_hash) VALUES (%s, %s, %s)",
            (account_id, email, password_hash(password)),
        )
        if not pilot_mode():
            cursor.execute("INSERT INTO console_workspaces (id,name) VALUES (%s,%s)", (workspace_id, "My workspace"))
            cursor.execute("INSERT INTO console_projects (id,workspace_id,name) VALUES (%s,%s,%s)",
                           (project_id, workspace_id, "Production"))
        cursor.execute(
            "INSERT INTO console_memberships (workspace_id, subject, role) VALUES (%s, %s, %s)",
            (workspace_id, subject, role),
        )
        cursor.execute(
            "INSERT INTO console_project_access (workspace_id, subject, project_id) VALUES (%s, %s, %s)",
            (workspace_id, subject, project_id),
        )
        cursor.execute(
            "INSERT INTO account_workspaces (account_id, workspace_id) VALUES (%s, %s)",
            (account_id, workspace_id),
        )
    account = {
        "account_id": account_id,
        "email": email,
        "subject": subject,
        "workspace_id": workspace_id,
        "project_id": project_id,
    }
    if pilot_mode():
        return account
    try:
        from .account_tokens import send_verification
        send_verification(account_id, email)
    except Exception:
        pass
    return account


def authenticate_account(email: str, password: str) -> dict:
    email = email.strip().lower()
    with saas_db(writable=False) as cursor:
        row = cursor.execute(
            "SELECT id, email, password_hash FROM accounts WHERE email = %s", (email,)
        ).fetchone()
        if not row or not password_verify(password, row["password_hash"]):
            raise HTTPException(401, "Invalid email or password")
        link = cursor.execute(
            """
            SELECT w.id AS workspace_id, p.id AS project_id
            FROM account_workspaces aw
            JOIN console_workspaces w ON w.id = aw.workspace_id
            JOIN console_projects p ON p.workspace_id = w.id
            JOIN console_memberships m ON m.workspace_id=w.id AND m.subject='account:' || aw.account_id
            LEFT JOIN console_project_access a ON a.workspace_id=w.id AND a.project_id=p.id AND a.subject=m.subject
            WHERE aw.account_id = %s AND (m.role='admin' OR a.project_id IS NOT NULL)
            ORDER BY w.id, p.id LIMIT 1
            """,
            (row["id"],),
        ).fetchone()
    if not link:
        raise HTTPException(500, "Account is missing a workspace")
    return {
        "account_id": row["id"],
        "email": row["email"],
        "subject": f"account:{row['id']}",
        "workspace_id": link["workspace_id"],
        "project_id": link["project_id"],
    }


def save_provider_credential(project_id: str, provider: str, api_key: str, account: str = "default") -> dict:
    if provider not in {"openai", "anthropic"}:
        raise HTTPException(400, "Unsupported provider")
    api_key = api_key.strip()
    if not 20 <= len(api_key) <= 256:
        raise HTTPException(400, "Provider API key looks invalid")
    account = (account or "default").strip()[:64] or "default"
    hint = api_key[:3] + "…" + api_key[-4:]
    try:
        blob = encrypt_secret(api_key)
        credentials_key()
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc
    with saas_db() as cursor:
        cursor.execute(
            """
            INSERT INTO provider_credentials (project_id, provider, ciphertext, provider_account, key_hint, updated_at)
            VALUES (%s, %s, %s, %s, %s, now())
            ON CONFLICT (project_id, provider) DO UPDATE SET
                ciphertext = EXCLUDED.ciphertext,
                provider_account = EXCLUDED.provider_account,
                key_hint = EXCLUDED.key_hint,
                updated_at = now()
            """,
            (project_id, provider, blob, account, hint),
        )
    cache_bust.bust_provider(project_id, provider)
    return {"provider": provider, "key_hint": hint, "provider_account": account}


def list_provider_credentials(project_id: str) -> list[dict]:
    with saas_db(writable=False) as cursor:
        rows = cursor.execute(
            """
            SELECT provider, provider_account, key_hint, updated_at
            FROM provider_credentials WHERE project_id = %s ORDER BY provider
            """,
            (project_id,),
        ).fetchall()
    return rows


def delete_provider_credential(project_id: str, provider: str) -> None:
    with saas_db() as cursor:
        cursor.execute(
            "DELETE FROM provider_credentials WHERE project_id = %s AND provider = %s",
            (project_id, provider),
        )
    cache_bust.bust_provider(project_id, provider)


def mint_gateway_key(project_id: str, label: str = "default") -> dict:
    label = (label or "default").strip()[:64] or "default"
    secret = "lws_" + secrets.token_urlsafe(32)
    key_id = _slug("key")
    digest = api_key_digest(secret)
    prefix = secret[:8]
    with saas_db() as cursor:
        cursor.execute(
            """
            INSERT INTO gateway_api_keys (id, project_id, sha256, prefix, label)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (key_id, project_id, digest, prefix, label),
        )
    return {"id": key_id, "prefix": prefix, "label": label, "secret": secret}


def list_gateway_keys(project_id: str) -> list[dict]:
    with saas_db(writable=False) as cursor:
        return cursor.execute(
            """
            SELECT id, prefix, label, created_at, revoked_at
            FROM gateway_api_keys WHERE project_id = %s ORDER BY created_at DESC
            """,
            (project_id,),
        ).fetchall()


def list_account_scopes(account_id: str) -> list[dict]:
    with saas_db(writable=False) as cursor:
        return cursor.execute(
            """
            SELECT w.id AS workspace_id, w.name AS workspace_name,
                   p.id AS project_id, p.name AS project_name, m.role
            FROM account_workspaces aw
            JOIN console_workspaces w ON w.id = aw.workspace_id
            JOIN console_memberships m ON m.workspace_id = w.id AND m.subject = %s
            JOIN console_projects p ON p.workspace_id = w.id
            WHERE aw.account_id = %s
            ORDER BY w.id, p.id
            """,
            (f"account:{account_id}", account_id),
        ).fetchall()


def create_workspace(account_id: str, name: str) -> dict:
    name = (name or "").strip()[:80] or "Workspace"
    workspace_id = _slug("ws")
    project_id = _slug("proj")
    subject = f"account:{account_id}"
    with saas_db() as cursor:
        cursor.execute("INSERT INTO console_workspaces (id, name) VALUES (%s, %s)", (workspace_id, name))
        cursor.execute(
            "INSERT INTO console_projects (id, workspace_id, name) VALUES (%s, %s, %s)",
            (project_id, workspace_id, "Production"),
        )
        cursor.execute(
            "INSERT INTO console_memberships (workspace_id, subject, role) VALUES (%s, %s, 'admin')",
            (workspace_id, subject),
        )
        cursor.execute(
            "INSERT INTO console_project_access (workspace_id, subject, project_id) VALUES (%s, %s, %s)",
            (workspace_id, subject, project_id),
        )
        cursor.execute(
            "INSERT INTO account_workspaces (account_id, workspace_id) VALUES (%s, %s)",
            (account_id, workspace_id),
        )
    return {"workspace_id": workspace_id, "project_id": project_id, "workspace_name": name}


def create_project(account_id: str, workspace_id: str, name: str) -> dict:
    name = (name or "").strip()[:80] or "Project"
    subject = f"account:{account_id}"
    project_id = _slug("proj")
    with saas_db() as cursor:
        owned = cursor.execute(
            "SELECT 1 FROM account_workspaces WHERE account_id = %s AND workspace_id = %s",
            (account_id, workspace_id),
        ).fetchone()
        if not owned:
            raise HTTPException(403, "Workspace access denied")
        cursor.execute(
            "INSERT INTO console_projects (id, workspace_id, name) VALUES (%s, %s, %s)",
            (project_id, workspace_id, name),
        )
        cursor.execute(
            """
            INSERT INTO console_project_access (workspace_id, subject, project_id)
            VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
            """,
            (workspace_id, subject, project_id),
        )
    return {"workspace_id": workspace_id, "project_id": project_id, "project_name": name}


def assert_project_access(account_id: str, workspace_id: str, project_id: str) -> None:
    with saas_db(writable=False) as cursor:
        row = cursor.execute(
            """
            SELECT 1 FROM account_workspaces aw
            JOIN console_projects p ON p.workspace_id = aw.workspace_id
            WHERE aw.account_id = %s AND aw.workspace_id = %s AND p.id = %s
            """,
            (account_id, workspace_id, project_id),
        ).fetchone()
        if not row:
            raise HTTPException(403, "Project access denied")


def list_billing_scopes(project_id: str) -> list[dict]:
    with saas_db(writable=False) as cursor:
        return cursor.execute(
            """
            SELECT provider, scope_id, project_id FROM console_billing_scopes
            WHERE project_id = %s ORDER BY provider, scope_id
            """,
            (project_id,),
        ).fetchall()


def upsert_billing_scope(project_id: str, provider: str, scope_id: str) -> dict:
    if provider not in {"openai", "anthropic"}:
        raise HTTPException(400, "Unsupported provider")
    scope_id = (scope_id or "").strip()[:135]
    if not scope_id:
        raise HTTPException(400, "Scope ID is required")
    with saas_db() as cursor:
        cursor.execute(
            """
            INSERT INTO console_billing_scopes (provider, scope_id, project_id)
            VALUES (%s, %s, %s)
            ON CONFLICT (provider, scope_id) DO UPDATE SET project_id = EXCLUDED.project_id
            """,
            (provider, scope_id, project_id),
        )
    return {"provider": provider, "scope_id": scope_id, "project_id": project_id}


def delete_billing_scope(project_id: str, provider: str, scope_id: str) -> None:
    with saas_db() as cursor:
        cursor.execute(
            "DELETE FROM console_billing_scopes WHERE project_id = %s AND provider = %s AND scope_id = %s",
            (project_id, provider, scope_id),
        )


def revoke_gateway_key(project_id: str, key_id: str) -> None:
    with saas_db() as cursor:
        row = cursor.execute(
            """
            SELECT sha256 FROM gateway_api_keys
            WHERE id = %s AND project_id = %s AND revoked_at IS NULL
            """,
            (key_id, project_id),
        ).fetchone()
        if not row:
            raise HTTPException(404, "API key not found")
        cursor.execute(
            "UPDATE gateway_api_keys SET revoked_at = now() WHERE id = %s AND project_id = %s",
            (key_id, project_id),
        )
    cache_bust.bust_gateway_key(row["sha256"])
