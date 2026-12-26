import argparse
import logging
import os
import signal
import threading
import time
from pathlib import Path

from psycopg import Error as PostgresError
from redis import Redis
from redis.exceptions import RedisError

from lws.db import connect, migrate
from .worker import HEARTBEAT_SECONDS, run_writer


def main() -> int:
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--migrate", action="store_true")
    mode.add_argument("--direct", action="store_true", help="consume only the isolated v2 reporting stream")
    mode.add_argument("--check-ready", action="store_true", help="check the local readiness heartbeat")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ready_file = os.environ.get("LWS_WRITER_READY_FILE")
    ready_path = Path(ready_file) if ready_file else None
    if args.check_ready:
        try:
            return 0 if ready_path and 0 <= time.time() - ready_path.stat().st_mtime < HEARTBEAT_SECONDS else 1
        except OSError:
            return 1
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        logging.error("DATABASE_URL is required")
        return 1
    try:
        if args.migrate:
            # Neon: use the direct (non-pooler) URL for migrations / advisory locks.
            migrate_url = (
                os.environ.get("LWS_MIGRATE_DATABASE_URL")
                or os.environ.get("DATABASE_URL_UNPOOLED")
                or database_url
            )
            with connect(migrate_url) as db:
                migrate(db)
            return 0
        redis_url = os.environ.get("GW_REDIS_URL")
        if not redis_url:
            logging.error("GW_REDIS_URL is required")
            return 1
        # Upstash (rediss://) needs a bit more headroom than loopback Redis.
        timeout = 5 if redis_url.startswith("rediss://") else 2
        redis = Redis.from_url(redis_url, socket_connect_timeout=timeout, socket_timeout=max(timeout, 3))
        stop = threading.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.set())
        with redis:
            run_writer(redis, database_url, Path(os.environ.get("GW_PRICE_DIR", "prices")), stop, ready_path=ready_path, direct=args.direct)
        return 0
    except (OSError, PostgresError, RedisError, ValueError) as exc:
        logging.error("Writer stopped (%s)", type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
