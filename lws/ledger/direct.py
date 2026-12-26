"""Consume only normalized reports from the private collector's v2 stream."""

import hashlib
import json
import re

from psycopg.types.json import Jsonb

from .worker import INSERT_REQUEST, PriceVersionUnavailable, ensure_partition, ensure_price_version, read_event


def classify(db, price_dir, raw, event, feed):
    if event.get("rejected") is True:
        return "rejected"
    if (event.get("project_id"), event.get("provider"), event.get("provider_account")) != (
        feed[0], feed[1], "direct:" + feed[2]
    ):
        return "rejected"
    row, _ = read_event(raw, direct=True)
    if row["finished_at"] < row["started_at"] or row["status"] not in ("ok", "error", "cancelled"):
        return "rejected"
    delivery_id = row["attempt_id"]
    # A retransmission after a rate-book update must remain a duplicate.
    evidence = {key: value for key, value in event.items() if key not in {
        "price_version", "price_sha256", "cost_evidence", "cost_status", "cost_pico_usd",
    }}
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    previous = db.execute("""
        SELECT fingerprint FROM reporting_receipts WHERE feed_id=%s AND delivery_id=%s
    """, (row["feed_id"], delivery_id)).fetchone()
    if previous:
        return "duplicate" if previous[0] == digest else "conflict"
    active = db.execute("""
        SELECT feed_id FROM reporting_cutovers
        WHERE (project_id,provider,scope_id)=(%s,%s,%s) AND effective_at <= %s
        ORDER BY effective_at DESC LIMIT 1
    """, (*feed, row["started_at"])).fetchone()
    selected = active == (row["feed_id"],)
    preview = None
    ensure_price_version(db, price_dir, row["price_version"], row["price_sha256"])
    if selected:
        # The request PK is global within a day. Namespace producer IDs by feed.
        row["attempt_id"] = hashlib.sha256(f'{row["feed_id"]}:{delivery_id}'.encode()).hexdigest()[:32]
        ensure_partition(db, row["start_day_utc"])
        if db.execute(INSERT_REQUEST, row).rowcount != 1:
            return "conflict"
    else:
        preview = Jsonb({
            "model": row["served_model"], "service_tier": row["service_tier"],
            "usage": row["usage"].obj if row["usage"] is not None else None,
            "cost_pico_usd": row["cost_pico_usd"], "price_version": row["price_version"],
            "price_sha256": row["price_sha256"],
        })
    db.execute("""
        INSERT INTO reporting_receipts
            (feed_id,delivery_id,fingerprint,started_at,finished_at,cost_status,start_day_utc,attempt_id,preview)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """, (row["feed_id"], delivery_id, digest, row["started_at"], row["finished_at"], row["cost_status"],
          row["start_day_utc"] if selected else None, row["attempt_id"] if selected else None, preview))
    return "accepted" if selected else "preview"


def persist_direct(db, price_dir, entries):
    rejected = []
    pending = []
    for entry_id, fields in entries:
        try:
            raw = fields[b"event"]
            event = json.loads(raw)
            feed_id = event["feed_id"]
            if event.get("schema_version") != 2 or not re.fullmatch("[a-zA-Z0-9._-]{1,96}", feed_id):
                raise ValueError("invalid feed")
            pending.append((feed_id, entry_id, raw, event))
        except (KeyError, TypeError, ValueError, RecursionError):
            rejected.append(entry_id)
    with db.transaction():
        feeds = {}
        for feed_id, entry_id, raw, event in sorted(pending, key=lambda item: item[0]):
            if feed_id not in feeds:
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 3))", (feed_id,))
                feeds[feed_id] = db.execute("""
                    SELECT project_id, provider, scope_id FROM reporting_feeds
                    JOIN console_billing_scopes USING (project_id, provider, scope_id)
                    WHERE id=%s
                """, (feed_id,)).fetchone()
            feed = feeds[feed_id]
            if not feed:
                rejected.append(entry_id)
                continue
            stream_id = entry_id.decode("ascii")
            outcome = db.execute("SELECT outcome FROM reporting_outcomes WHERE stream_id=%s", (stream_id,)).fetchone()
            if outcome:
                result = outcome[0]
            else:
                try:
                    result = classify(db, price_dir, raw, event, feed)
                except PriceVersionUnavailable:
                    raise
                except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                    result = "rejected"
                db.execute("INSERT INTO reporting_outcomes (stream_id,feed_id,outcome) VALUES (%s,%s,%s)",
                           (stream_id, feed_id, result))
            if result in ("conflict", "rejected"):
                rejected.append(entry_id)
    return rejected
