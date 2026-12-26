import hashlib
import json
import logging
import re
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import yaml
from psycopg import sql
from psycopg.types.json import Jsonb
from redis.exceptions import RedisError, ResponseError

from lws.db import ROOT, connect, migrate

STREAM = "lws:attempts"
DIRECT_STREAM = "lws:usage:v2"
GROUP = "ledger"
HEARTBEAT = "lws:writer:healthy"
HEARTBEAT_SECONDS = 5
BATCH_SIZE = 200

INSERT_REQUEST = """
INSERT INTO requests (
    start_day_utc, attempt_id, request_id, project_id, virtual_key_id, provider, provider_account,
    provider_request_id, endpoint, requested_model, served_model, service_tier,
    customer, feature, team, run_id, env, stream, started_at, finished_at, ttfb_us,
    status, http_status, usage, price_version, price_sha256, cost_pico_usd, cost_status,
    cost_evidence, recorded_at, feed_id
) VALUES (
    %(start_day_utc)s, %(attempt_id)s, %(request_id)s, %(project_id)s, %(virtual_key_id)s,
    %(provider)s, %(provider_account)s, %(provider_request_id)s, %(endpoint)s,
    %(requested_model)s, %(served_model)s, %(service_tier)s, %(customer)s, %(feature)s,
    %(team)s, %(run_id)s, %(env)s, %(stream)s, %(started_at)s, %(finished_at)s, %(ttfb_us)s,
    %(status)s, %(http_status)s, %(usage)s, %(price_version)s, %(price_sha256)s,
    %(cost_pico_usd)s, %(cost_status)s, %(cost_evidence)s, clock_timestamp(), %(feed_id)s
)
ON CONFLICT (start_day_utc, attempt_id) DO NOTHING
"""
INSERT_RESERVATION = """
INSERT INTO reservations (id, start_day_utc, attempt_id, state, reserved_nano_usd,
    actual_nano_usd, budget_windows, soft_budgets)
VALUES (%(id)s, %(start_day_utc)s, %(attempt_id)s, %(state)s, %(reserved_nano_usd)s,
    %(actual_nano_usd)s, %(budget_windows)s, %(soft_budgets)s)
ON CONFLICT (id) DO NOTHING
"""
USAGE_FIELDS = {
    "input_tokens", "output_tokens", "reasoning_tokens", "cached_read_tokens",
    "cache_write_5m_tokens", "cache_write_1h_tokens", "cache_write_30m_tokens", "cache_write_12h_tokens",
}
COST_STATUSES = {"priced", "missing_usage", "invalid_usage", "unsupported_usage", "unpriced"}
CACHE_COMPONENTS = {
    "cache_read": "cached_read_tokens",
    "cache_write_5m": "cache_write_5m_tokens",
    "cache_write_1h": "cache_write_1h_tokens",
    "cache_write_30m": "cache_write_30m_tokens",
    "cache_write_12h": "cache_write_12h_tokens",
}


class PriceVersionUnavailable(ValueError):
    pass


def ensure_partition(db, day):
    table = f"requests_{day:%Y%m%d}"
    if db.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is not None:
        return
    db.execute("SELECT pg_advisory_xact_lock(1145129986)")
    db.execute(
        sql.SQL("CREATE TABLE IF NOT EXISTS {} PARTITION OF requests FOR VALUES FROM ({}) TO ({})").format(
            sql.Identifier(table), sql.Literal(day), sql.Literal(day + timedelta(days=1))
        )
    )


def ensure_price_version(db, directory, version, sha):
    stored = db.execute("SELECT sha256 FROM price_versions WHERE version = %s", (version,)).fetchone()
    if stored is not None:
        if stored[0] != sha:
            raise PriceVersionUnavailable("price version hash mismatch")
        return
    for path in directory.glob("*.yaml"):
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            continue
        body = yaml.safe_load(raw)
        if body["version"] != version or body["currency"] != "USD":
            raise PriceVersionUnavailable("inconsistent price book metadata")
        db.execute(
            "INSERT INTO price_versions (version, sha256, effective_from, currency, yaml_body) "
            "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (version) DO NOTHING",
            (version, sha, body["effective_from"], body["currency"], raw.decode("utf-8")),
        )
        return
    raise PriceVersionUnavailable("price book snapshot unavailable")


def text_field(record, field):
    value = record[field]
    if not isinstance(value, str) or not value or len(value) > 512 or "\x00" in value:
        raise ValueError("invalid metadata field")
    return value


def optional_text(record, field):
    return text_field(record, field) if record.get(field) else None


def integer_field(value, minimum=0, maximum=2**63 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid integer field")
    return value


def read_cost_evidence(evidence, usage, cost):
    if evidence is None:
        return None
    if not isinstance(evidence, dict) or cost is None or usage is None:
        raise ValueError("cost evidence requires usage and a priced amount")
    long_context = evidence["long_context"]
    charges = evidence["charges"]
    if type(long_context) is not bool or not isinstance(charges, list) or len(charges) > 7:
        raise ValueError("invalid cost evidence")
    expected = {component: usage.get(field, 0) for component, field in CACHE_COMPONENTS.items()}
    expected["input"] = usage["input_tokens"] - sum(expected.values())
    expected["output"] = usage["output_tokens"]
    if expected["input"] < 0 or usage.get("reasoning_tokens", 0) > expected["output"]:
        raise ValueError("invalid priced usage breakdown")
    remaining = {component: tokens for component, tokens in expected.items() if tokens > 0}

    sanitized = []
    total = 0
    for charge in charges:
        name = text_field(charge, "component")
        tokens = integer_field(charge["tokens"], minimum=1)
        rate = integer_field(charge["rate_pico_usd_per_token"])
        amount = integer_field(charge["cost_pico_usd"])
        if remaining.pop(name, None) != tokens or tokens * rate != amount:
            raise ValueError("cost evidence disagrees with usage or rate")
        total += amount
        sanitized.append({
            "component": name, "tokens": tokens, "rate_pico_usd_per_token": rate, "cost_pico_usd": amount,
        })
    if remaining or total != cost:
        raise ValueError("cost evidence does not reproduce the recorded total")
    return Jsonb({"long_context": long_context, "charges": sanitized})


def read_event(raw, *, direct=False):
    event = json.loads(raw)
    if event.get("schema_version") != (2 if direct else 1):
        raise ValueError("unsupported event schema")
    tags = event["tags"]
    row = {name: text_field(tags, name) for name in ("customer", "feature", "team", "run_id", "env")}
    row.update(
        (name, text_field(event, name)) for name in (
            "attempt_id", "request_id", "project_id", "provider", "provider_account",
            "endpoint", "requested_model", "status", "price_version", "price_sha256", "cost_status",
        )
    )
    row["feed_id"] = text_field(event, "feed_id") if direct else None
    row["virtual_key_id"] = None if direct else text_field(event, "virtual_key_id")
    if direct and (event.get("reservation") is not None or event.get("virtual_key_id")):
        raise ValueError("direct reports cannot reserve budgets")
    for name in ("provider_request_id", "served_model", "service_tier"):
        row[name] = optional_text(event, name)
    if (not re.fullmatch(r"[0-9a-f]{32}", row["attempt_id"]) or
            not re.fullmatch(r"[0-9a-f]{64}", row["price_sha256"]) or
            row["cost_status"] not in COST_STATUSES):
        raise ValueError("invalid attempt metadata")
    for name in ("started_at", "finished_at"):
        time_value = datetime.fromisoformat(event[name])
        if time_value.tzinfo is None:
            raise ValueError("timestamp missing a timezone")
        row[name] = time_value.astimezone(timezone.utc)
    row["start_day_utc"] = row["started_at"].date()
    for name, maximum in (("ttfb_us", 2**63 - 1), ("http_status", 599), ("cost_pico_usd", 2**63 - 1)):
        value = event.get(name)
        row[name] = integer_field(value, maximum=maximum) if value is not None else None
    if (row["cost_status"] == "priced") != (row["cost_pico_usd"] is not None):
        raise ValueError("cost and status disagree")
    if type(event["stream"]) is not bool:
        raise ValueError("invalid stream status")
    row["stream"] = event["stream"]
    reported_usage = event.get("usage")
    usage = None if reported_usage is None else {
        name: integer_field(value) for name, value in reported_usage.items() if name in USAGE_FIELDS
    }
    row["usage"] = None if usage is None else Jsonb(usage)
    row["cost_evidence"] = read_cost_evidence(event.get("cost_evidence"), usage, row["cost_pico_usd"])
    r = event.get("reservation")
    if r is None:
        return row, None
    reservation = {
        "id": text_field(r, "id"),
        "start_day_utc": row["start_day_utc"],
        "attempt_id": row["attempt_id"],
        "state": text_field(r, "state"),
        "reserved_nano_usd": integer_field(r["reserved_nano_usd"]),
        "actual_nano_usd": integer_field(r["actual_nano_usd"]) if r.get("actual_nano_usd") is not None else None,
        "budget_windows": Jsonb([
            {name: text_field(window, name) for name in ("budget_id", "window")}
            for window in r.get("windows") or []
        ]),
        "soft_budgets": Jsonb([text_field({"id": value}, "id") for value in r.get("soft_budgets") or []]),
    }
    return row, reservation


def persist_batch(db, price_dir, entries):
    requests, reservations, rejected = [], [], []
    for entry_id, fields in entries:
        try:
            request, reservation = read_event(fields[b"event"])
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            rejected.append(entry_id)
            continue
        requests.append(request)
        if reservation is not None:
            reservations.append(reservation)
    with db.transaction():
        for day in sorted({row["start_day_utc"] for row in requests}):
            ensure_partition(db, day)
        for version, sha in sorted({(row["price_version"], row["price_sha256"]) for row in requests}):
            ensure_price_version(db, price_dir, version, sha)
        with db.cursor() as cursor:
            if requests:
                cursor.executemany(INSERT_REQUEST, requests)
            if reservations:
                cursor.executemany(INSERT_RESERVATION, reservations)
    return rejected


def acknowledge(redis, entries, rejected, stream=STREAM):
    ids = [entry_id for entry_id, _ in entries]
    with redis.pipeline(transaction=True) as transaction:
        for entry_id in rejected:
            transaction.xadd(stream + ":invalid", {"id": entry_id}, maxlen=1000, approximate=False)
        transaction.xack(stream, GROUP, *ids)
        transaction.xdel(stream, *ids)
        transaction.execute()


def create_group(redis, stream=STREAM):
    try:
        redis.xgroup_create(stream, GROUP, id="0-0", mkstream=True)
    except ResponseError as exc:
        if not str(exc).startswith("BUSYGROUP"):
            raise


def mark_ready(path, healthy):
    if path is None:
        return
    try:
        if healthy:
            path.touch(exist_ok=True)
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:
        logging.warning("Could not update writer readiness (%s)", type(exc).__name__)


def run_writer(redis, database_url, price_dir, stop: threading.Event, *, ready_path=None, direct=False):
    stream = DIRECT_STREAM if direct else STREAM
    heartbeat = "lws:writer:v2:healthy" if direct else HEARTBEAT
    if direct:
        from .direct import persist_direct as store
    else:
        store = persist_batch
    consumer = f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
    pending, db = [], None
    group_ready = False
    heartbeat_time = 0.0
    reclaim_time = 0.0
    reclaim_cursor = "0-0"
    mark_ready(ready_path, False)
    try:
        while not stop.is_set():
            try:
                if db is None:
                    db = connect(database_url)
                if not group_ready:
                    create_group(redis, stream)
                    group_ready = True
                if time.monotonic() >= heartbeat_time:
                    db.execute("SELECT 1 FROM requests LIMIT 0")
                    redis.set(heartbeat, "1", ex=HEARTBEAT_SECONDS)
                    mark_ready(ready_path, True)
                    heartbeat_time = time.monotonic() + 1
                if not pending and time.monotonic() >= reclaim_time:
                    reclaim_cursor, pending, *_ = redis.xautoclaim(
                        stream, GROUP, consumer, min_idle_time=30_000,
                        start_id=reclaim_cursor, count=BATCH_SIZE,
                    )
                    reclaim_time = time.monotonic() + 1
                if not pending:
                    reply = redis.xreadgroup(GROUP, consumer, {stream: ">"}, count=BATCH_SIZE, block=500)
                    pending = reply[0][1] if reply else []
                if pending:
                    rejected = store(db, price_dir, pending)
                    acknowledge(redis, pending, rejected, stream)
                    if rejected:
                        logging.warning("Rejected %s invalid usage events", len(rejected))
                    pending = []
            except (psycopg.Error, RedisError, OSError, PriceVersionUnavailable) as exc:
                mark_ready(ready_path, False)
                logging.warning("Ledger delivery delayed (%s)", type(exc).__name__)
                if db is not None:
                    db.close()
                    db = None
                group_ready = False
                heartbeat_time = 0.0
                stop.wait(1)
    finally:
        mark_ready(ready_path, False)
        if db is not None:
            db.close()
