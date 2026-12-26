"""Email verification and password-reset tokens."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from .crypto_box import api_key_digest, password_hash
from .mailer import send_reset, send_verify
from .saas import _slug, saas_db


def issue_token(account_id: str, purpose: str, *, hours: int) -> str:
    raw = secrets.token_urlsafe(32)
    digest = api_key_digest(raw)
    token_id = _slug("tok")
    expires = datetime.now(timezone.utc) + timedelta(hours=hours)
    with saas_db() as cursor:
        cursor.execute(
            "UPDATE account_tokens SET used_at = now() WHERE account_id = %s AND purpose = %s AND used_at IS NULL",
            (account_id, purpose),
        )
        cursor.execute(
            """
            INSERT INTO account_tokens (id, account_id, purpose, sha256, expires_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (token_id, account_id, purpose, digest, expires),
        )
    return raw


def consume_token(raw: str, purpose: str) -> str:
    digest = api_key_digest(raw)
    with saas_db() as cursor:
        row = cursor.execute(
            """
            SELECT id, account_id, expires_at, used_at FROM account_tokens
            WHERE sha256 = %s AND purpose = %s
            """,
            (digest, purpose),
        ).fetchone()
        if not row or row["used_at"] is not None:
            raise HTTPException(400, "Invalid or expired link")
        if row["expires_at"] < datetime.now(timezone.utc):
            raise HTTPException(400, "Invalid or expired link")
        cursor.execute("UPDATE account_tokens SET used_at = now() WHERE id = %s", (row["id"],))
        return row["account_id"]


def send_verification(account_id: str, email: str) -> None:
    token = issue_token(account_id, "verify", hours=24)
    send_verify(email, token)


def verify_email(raw: str) -> None:
    account_id = consume_token(raw, "verify")
    with saas_db() as cursor:
        cursor.execute(
            "UPDATE accounts SET email_verified_at = COALESCE(email_verified_at, now()) WHERE id = %s",
            (account_id,),
        )


def start_password_reset(email: str) -> None:
    email = email.strip().lower()
    with saas_db(writable=False) as cursor:
        row = cursor.execute("SELECT id, email FROM accounts WHERE email = %s", (email,)).fetchone()
    if not row:
        return
    token = issue_token(row["id"], "reset", hours=1)
    send_reset(row["email"], token)


def complete_password_reset(raw: str, password: str) -> None:
    if not 10 <= len(password) <= 200:
        raise HTTPException(400, "Password must be 10–200 characters")
    account_id = consume_token(raw, "reset")
    with saas_db() as cursor:
        cursor.execute(
            "UPDATE accounts SET password_hash = %s WHERE id = %s",
            (password_hash(password), account_id),
        )
