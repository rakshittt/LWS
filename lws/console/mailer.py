"""Transactional email for verify/reset (console or SMTP)."""

from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


def console_base() -> str:
    return os.environ.get("LWS_CONSOLE_BASE", "http://127.0.0.1:8090").rstrip("/")


def send_mail(*, to: str, subject: str, body: str) -> None:
    driver = os.environ.get("LWS_MAIL_DRIVER", "console").lower()
    if driver == "smtp":
        _smtp(to, subject, body)
        return
    logger.info("Transactional email suppressed by console driver. Configure SMTP for delivery.")


def send_verify(email: str, token: str) -> None:
    link = f"{console_base()}/verify?token={token}"
    send_mail(
        to=email,
        subject="Verify your LWS account",
        body=f"Verify your email for LWS Cloud:\n\n{link}\n\nThis link expires in 24 hours.",
    )


def send_reset(email: str, token: str) -> None:
    link = f"{console_base()}/reset?token={token}"
    send_mail(
        to=email,
        subject="Reset your LWS password",
        body=f"Reset your LWS password:\n\n{link}\n\nThis link expires in 1 hour. If you did not request this, ignore the email.",
    )


def _smtp(to: str, subject: str, body: str) -> None:
    raw = os.environ.get("LWS_SMTP_URL", "")
    if not raw:
        raise RuntimeError("Set LWS_SMTP_URL for SMTP mail")
    parsed = urlparse(raw)
    if parsed.scheme not in {"smtp", "smtps"}:
        raise RuntimeError("LWS_SMTP_URL must use smtp:// or smtps://")
    host = parsed.hostname or "localhost"
    port = parsed.port or (465 if parsed.scheme == "smtps" else 587)
    user = parsed.username or ""
    password = parsed.password or ""
    from_addr = os.environ.get("LWS_MAIL_FROM") or (user if "@" in user else f"noreply@{host}")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to
    msg.set_content(body)
    if parsed.scheme == "smtps":
        with smtplib.SMTP_SSL(host, port, timeout=10) as smtp:
            if user:
                smtp.login(user, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=10) as smtp:
            smtp.starttls()
            if user:
                smtp.login(user, password)
            smtp.send_message(msg)
