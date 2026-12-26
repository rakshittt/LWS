"""Check a disposable Redis stream with the writer's delivery and recovery operations."""
import os
from uuid import uuid4

from redis import Redis
from redis.exceptions import RedisError

from .worker import GROUP, acknowledge, create_group


def check(client):
    stream = "lws:preflight:" + uuid4().hex
    # TTL also covers a client disconnect after the append.
    entry = client.eval("""
        if redis.call('XLEN', KEYS[1]) > 0 then return 0 end
        local id = redis.call('XADD', KEYS[1], '*', 'event', 'probe')
        redis.call('EXPIRE', KEYS[1], 120)
        return id
    """, 1, stream)
    if not entry:
        raise ValueError("temporary stream unavailable")
    try:
        create_group(client, stream)
        batch = client.xreadgroup(GROUP, "first", {stream: ">"}, count=1, block=500)
        if not batch or batch[0][1][0][0] != entry:
            raise ValueError("read failed")
        _, pending, *_ = client.xautoclaim(stream, GROUP, "recovery", 0, "0-0", count=1)
        if not pending or pending[0][0] != entry:
            raise ValueError("recovery failed")
        acknowledge(client, pending, [], stream)
        if client.xlen(stream) or client.xpending(stream, GROUP)["pending"]:
            raise ValueError("acknowledgement failed")
    finally:
        client.delete(stream)


def main():
    url = os.environ.get("GW_REDIS_URL", "")
    if not url.startswith("rediss://"):
        raise SystemExit("Set a TLS Redis URL in GW_REDIS_URL")
    try:
        with Redis.from_url(url, socket_connect_timeout=5, socket_timeout=5) as client:
            check(client)
    except (RedisError, OSError, ValueError, TypeError, IndexError, KeyError):
        raise SystemExit("Redis preflight failed. Check TLS, permissions and Streams support.") from None
    print("PASS Redis script, consumer group, reclaim, acknowledgement and deletion")


if __name__ == "__main__":
    main()
