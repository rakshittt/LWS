"""Signed session cookies for SaaS control-plane auth."""

from __future__ import annotations

import json
import os
import secrets
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from hashlib import sha256

from .saas import pilot_mode
from hmac import compare_digest, new as hmac_new

from fastapi import HTTPException, Request, Response

COOKIE = "lws_session"
CSRF_COOKIE = "lws_csrf"
FLASH_COOKIE = "lws_flash"
TTL_SECONDS = 60 * 60 * 24 * 14


def cookie_secure() -> bool:
    if pilot_mode() and os.getenv("VERCEL"):
        return True
    mode = os.environ.get("LWS_COOKIE_SECURE", "auto").strip().lower()
    if mode in {"1", "true", "yes", "on"}:
        return True
    if mode in {"0", "false", "no", "off"}:
        return False
    base = os.environ.get("LWS_PUBLIC_API_BASE", "")
    return base.startswith("https://")


def _secret() -> bytes:
    raw = os.environ.get("LWS_SESSION_SECRET", "")
    if not raw and not pilot_mode():
        raw = os.environ.get("LWS_CREDENTIALS_KEY", "")
    if len(raw) < 32:
        raise HTTPException(503, "Set LWS_SESSION_SECRET (at least 32 characters) for SaaS auth")
    return sha256(raw.encode()).digest()


def _sign(payload: bytes) -> str:
    sig = hmac_new(_secret(), payload, sha256).digest()
    return urlsafe_b64encode(payload).decode().rstrip("=") + "." + urlsafe_b64encode(sig).decode().rstrip("=")


def _verify(token: str) -> dict | None:
    try:
        body_b64, sig_b64 = token.split(".", 1)
        pad = lambda s: s + "=" * (-len(s) % 4)
        payload = urlsafe_b64decode(pad(body_b64))
        sig = urlsafe_b64decode(pad(sig_b64))
        expected = hmac_new(_secret(), payload, sha256).digest()
        if not compare_digest(sig, expected):
            return None
        data = json.loads(payload)
    except Exception:
        return None
    if int(data.get("exp", 0)) < int(time.time()):
        return None
    return data


def set_session(response: Response, account: dict) -> None:
    payload = json.dumps({
        "pilot": pilot_mode(),
        "account_id": account["account_id"],
        "email": account["email"],
        "subject": account["subject"],
        "workspace_id": account["workspace_id"],
        "project_id": account["project_id"],
        "csrf": account.get("csrf") or secrets.token_urlsafe(24),
        "exp": int(time.time()) + TTL_SECONDS,
    }, separators=(",", ":")).encode()
    data = json.loads(payload)
    secure = cookie_secure()
    response.set_cookie(
        COOKIE, _sign(payload), httponly=True, samesite="lax",
        secure=secure, max_age=TTL_SECONDS, path="/",
    )
    response.set_cookie(
        CSRF_COOKIE, data["csrf"], httponly=False, samesite="lax",
        secure=secure, max_age=TTL_SECONDS, path="/",
    )


def clear_session(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


def current_account(request: Request) -> dict | None:
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    account = _verify(token)
    if account and account.get("pilot", False) == pilot_mode():
        return account
    return None


def require_account(request: Request) -> dict:
    account = current_account(request)
    if not account:
        raise HTTPException(401, "Sign in required")
    return account


def csrf_token(request: Request) -> str:
    account = current_account(request)
    if account and account.get("csrf"):
        return account["csrf"]
    existing = request.cookies.get(CSRF_COOKIE)
    if existing:
        return existing
    return secrets.token_urlsafe(24)


def ensure_csrf_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        CSRF_COOKIE, token, httponly=False, samesite="lax",
        secure=cookie_secure(), max_age=TTL_SECONDS, path="/",
    )


def require_csrf(request: Request, form_token: str | None = None) -> None:
    expected = request.cookies.get(CSRF_COOKIE) or ""
    account = current_account(request)
    if account and account.get("csrf"):
        expected = account["csrf"]
    provided = form_token or request.headers.get("x-csrf-token") or ""
    if not expected or not provided or not compare_digest(expected, provided):
        raise HTTPException(403, "Invalid CSRF token")


def set_flash(response: Response, value: str) -> None:
    response.set_cookie(
        FLASH_COOKIE, value, httponly=True, samesite="lax",
        max_age=300, path="/",
        secure=cookie_secure(),
    )


def pop_flash(request: Request, response: Response) -> str | None:
    value = request.cookies.get(FLASH_COOKIE)
    if value:
        response.delete_cookie(FLASH_COOKIE, path="/")
    return value
