"""Read a narrow, customer-approved usage JSONL export from stdin."""

import json
import os
import queue
import re
import sys
from datetime import datetime, timedelta

from .lws import COUNTS, TAGS, Reporter, opaque, usage_fields

REQUIRED = {"attempt_id", "endpoint", "requested_model", "started_at", "finished_at", "stream", "status"}
OPTIONAL = {"request_id", "provider_request_id", "served_model", "service_tier", "usage", "tags", "unsupported_usage"}


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate field")
    return obj


def project(raw):
    record = json.loads(raw, object_pairs_hook=unique)
    if (not isinstance(record, dict) or not REQUIRED <= record.keys() <= REQUIRED | OPTIONAL
            or record["endpoint"] not in COUNTS or not re.fullmatch("[a-f0-9]{32}", record["attempt_id"])
            or type(record["stream"]) is not bool or type(record.get("unsupported_usage", False)) is not bool
            or record["status"] not in ("ok", "error", "cancelled")):
        raise ValueError("invalid attempt")
    for name in ("started_at", "finished_at"):
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}(?:\.[0-9]{1,6})?Z", record[name]):
            raise ValueError("invalid timestamp")
        if datetime.fromisoformat(record[name]).utcoffset() != timedelta(0):
            raise ValueError("expected UTC")
    for name in ("request_id", "provider_request_id", "requested_model", "served_model", "service_tier"):
        if name in record and not opaque(record[name]):
            raise ValueError("invalid metadata")
    tags = record.get("tags", {})
    if not isinstance(tags, dict) or tags.keys() - TAGS or not all(opaque(v) for v in tags.values()):
        raise ValueError("invalid tags")
    usage = record.get("usage")
    if usage is not None:
        normalized = usage_fields(record["endpoint"], usage)
        if normalized != usage:
            raise ValueError("unexpected usage fields")
        record["usage"] = normalized
    return record


def main():
    try:
        reporter = Reporter(os.environ["LWS_COLLECTOR_ORIGIN"], os.environ["LWS_FEED_TOKEN"])
    except (KeyError, ValueError):
        print("Configure a local collector origin and feed token", file=sys.stderr)
        return 2
    invalid = 0
    while line := sys.stdin.buffer.readline(16385):
        if len(line) > 16384:
            while line and not line.endswith(b"\n"):
                line = sys.stdin.buffer.readline(16385)
            invalid += 1
            continue
        try:
            row = project(line)
            attempt = reporter.attempt(row["endpoint"], row["requested_model"])
            attempt.event.update(row)
            # A file producer can wait for capacity without blocking any model call.
            reporter._queue.put(attempt.event, timeout=5)
        except queue.Full:
            reporter.dropped += 1
        except (KeyError, TypeError, ValueError, RecursionError, OverflowError):
            invalid += 1
    drained = reporter.close(timeout=30)
    print(json.dumps({"queued": reporter.sent, "rejected": reporter.rejected + invalid,
                      "dropped": reporter.dropped, "drained": drained, "coverage": "unverified"}))
    return int(bool(invalid or reporter.rejected or reporter.dropped or not drained))


if __name__ == "__main__":
    raise SystemExit(main())
