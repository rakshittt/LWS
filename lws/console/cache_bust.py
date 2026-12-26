"""Invalidate gateway Redis caches when BYOK or LWS keys change."""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)


def _client():
    url = os.environ.get("GW_REDIS_URL") or os.environ.get("LWS_REDIS_URL") or ""
    if not url:
        return None
    try:
        from redis import Redis
        timeout = 5 if url.startswith("rediss://") else 1
        return Redis.from_url(url, socket_connect_timeout=timeout, socket_timeout=timeout)
    except Exception:
        return None


def bust_provider(project_id: str, provider: str) -> None:
    client = _client()
    if client is None:
        return
    try:
        client.delete(f"lws:cred:{project_id}:{provider}")
    except Exception as exc:
        logger.warning("credential cache bust failed: %s", exc)
    finally:
        try:
            client.close()
        except Exception:
            pass


def bust_gateway_key(digest_hex: str) -> None:
    client = _client()
    if client is None:
        return
    try:
        client.delete(f"lws:gwkey:{digest_hex}")
    except Exception as exc:
        logger.warning("gateway key cache bust failed: %s", exc)
    finally:
        try:
            client.close()
        except Exception:
            pass
