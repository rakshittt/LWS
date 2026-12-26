"""Rate limit for auth endpoints (Redis when available, else in-process)."""

from __future__ import annotations

import os
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import HTTPException, Request

_lock = Lock()
_hits: dict[str, deque[float]] = defaultdict(deque)


def _redis_client():
    url = os.environ.get("GW_REDIS_URL") or os.environ.get("LWS_REDIS_URL") or ""
    if not url:
        return None
    try:
        from redis import Redis
        timeout = 5 if url.startswith("rediss://") else 1
        return Redis.from_url(url, socket_connect_timeout=timeout, socket_timeout=timeout)
    except Exception:
        return None


def enforce(request: Request, *, limit: int = 20, window: float = 60.0) -> None:
    key = f"lws:rl:{request.url.path}:{request.client.host if request.client else 'unknown'}"
    client = _redis_client()
    if client is not None:
        try:
            count = client.incr(key)
            if count == 1:
                client.expire(key, int(window))
            if count > limit:
                raise HTTPException(429, "Too many attempts. Try again shortly.")
            return
        except HTTPException:
            raise
        except Exception:
            pass
        finally:
            try:
                client.close()
            except Exception:
                pass
    now = time.monotonic()
    with _lock:
        bucket = _hits[key]
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        if len(bucket) >= limit:
            raise HTTPException(429, "Too many attempts. Try again shortly.")
        bucket.append(now)
