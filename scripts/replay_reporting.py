"""Offline callback timing and delivery check, using disposable Redis and Postgres."""

import hashlib
import json
import secrets
import socket
import subprocess
import threading
import time
from collections import defaultdict
from math import ceil
from statistics import quantiles

from sdks.python.lws import RESPONSES, Reporter
from lws.ledger.test_worker import WriterIntegration
from lws.db import ROOT, connect
from lws.ledger.worker import DIRECT_STREAM, run_writer


def exercise(origin, token, count=1000, calls_per_second=100):
    response = {"model": "gpt-5.4-mini", "usage": {"input_tokens": 75, "output_tokens": 1186}}
    chunks = [{"type": "response.created"}, {"type": "response.completed", "response": response}]
    manifest = [(f"job-{i}" if i % 2 else f"web-{i}", i % 2 == 0) for i in range(count)]
    off, on = Reporter("", "", enabled=False), Reporter(origin, token)
    timings = defaultdict(list)
    for request_id, streamed in manifest:
        tick = time.perf_counter()
        for label, reporter in (("disabled", off), ("enabled", on)):
            start = time.perf_counter_ns()
            with reporter.attempt(RESPONSES, response["model"], stream=streamed, request_id=request_id) as attempt:
                if streamed:
                    items = attempt.watch(chunks)
                    first = next(items)
                    timings[label + "_first_chunk"].append(time.perf_counter_ns() - start)
                    if first is not chunks[0] or list(items) != chunks[1:]:
                        raise RuntimeError("stream order changed")
                elif attempt.observe(response) is not response:
                    raise RuntimeError("response changed")
            if not streamed:
                timings[label + "_completed"].append(time.perf_counter_ns() - start)
        time.sleep(max(0, tick + 1 / calls_per_second - time.perf_counter()))
    if not on.close(timeout=10):
        raise RuntimeError("reporter did not drain")
    p99 = {k: round(quantiles(v, n=100, method="inclusive")[98] / 1e6, 4) for k, v in timings.items()}
    return set(item[0] for item in manifest), {
        "target_calls_per_second": calls_per_second, "callback_p99_ms": p99,
        "queued": on.sent, "rejected": on.rejected, "dropped": on.dropped,
    }


def run(case):
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    address = f"127.0.0.1:{port}"
    token = secrets.token_urlsafe(32)
    feed = {"id": "sdk", "project_id": "local", "provider": "openai", "scope_id": "proj_fixture",
            "sha256": hashlib.sha256(token.encode()).hexdigest()}
    book = case.directory / "bench.yaml"
    book.write_text((ROOT / "prices/v0.1.yaml").read_text().replace("2026-12-05T", "2020-01-01T"))
    db = case.enterContext(connect(case.dsn))
    db.execute("""
        INSERT INTO console_workspaces VALUES ('workspace','Local');
        INSERT INTO console_projects VALUES ('local','workspace','Local');
        INSERT INTO console_billing_scopes VALUES ('openai','proj_fixture','local');
        INSERT INTO reporting_feeds VALUES ('sdk','local','openai','proj_fixture','sdk');
        INSERT INTO reporting_cutovers (project_id,provider,scope_id,feed_id,effective_at,selected_by)
        VALUES ('local','openai','proj_fixture','sdk',now() - interval '1 hour','operator');
    """)
    collector = subprocess.Popen([ROOT / ".local/bin/lws-collector"], cwd=ROOT, env={
        "LWS_COLLECTOR_ADDR": address, "LWS_FEEDS_JSON": json.dumps([feed]), "GW_PRICE_BOOK": str(book),
        "GW_REDIS_URL": "unix://" + str(case.directory / "redis.sock"),
    })
    case.addCleanup(case.stop_redis, collector)

    def available():
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            return False

    case.wait_for(available)
    def start_writer():
        stop = threading.Event()
        writer = threading.Thread(target=run_writer, args=(case.redis, case.dsn, case.directory, stop),
                                  kwargs={"direct": True}, daemon=True)
        writer.start()
        case.addCleanup(writer.join, 5)
        case.addCleanup(stop.set)
        return stop, writer

    stop, writer = start_writer()
    expected, result = exercise("http://" + address, token)
    case.wait_for(lambda: not case.redis.xlen(DIRECT_STREAM), timeout=30)
    rows = db.execute("""
        SELECT request_id, extract(epoch FROM recorded_at - finished_at), cost_status FROM requests
    """).fetchall()
    received = {row[0] for row in rows}
    missing = expected - received
    result.update(expected=len(expected), recorded=len(rows), duplicates=len(rows) - len(received),
                  unexpected=len(received - expected), missing_jobs=sum(s.startswith("job-") for s in missing),
                  missing_web=sum(s.startswith("web-") for s in missing), unpriced=sum(row[2] != "priced" for row in rows),
                  within_five_minutes=sum(0 <= row[1] <= 300 for row in rows),
                  max_delivery_seconds=float(max((row[1] for row in rows), default=0)))
    # Stop the disposable writer, measure backlog independently, and drain it.
    stop.set()
    writer.join(5)
    case.assertFalse(writer.is_alive())
    origin = "http://" + address
    burst = Reporter(origin, token)
    response = {"model": "gpt-5.4-mini", "usage": {"input_tokens": 15, "output_tokens": 2}}
    ids = {f"burst-{index}" for index in range(128)}
    for identifier in ids:
        with burst.attempt(RESPONSES, response["model"], request_id=identifier) as attempt:
            case.assertIs(attempt.observe(response), response)
    case.assertTrue(burst.close(timeout=10))
    backlog = case.redis.xlen(DIRECT_STREAM)
    case.assertEqual(backlog, len(ids))
    start_writer()
    case.wait_for(lambda: not case.redis.xlen(DIRECT_STREAM), timeout=30)
    saved = db.execute("SELECT request_id FROM requests WHERE request_id LIKE 'burst-%'").fetchall()
    case.assertCountEqual((row[0] for row in saved), ids)

    # A lost report must not interrupt the application stream or repeat inference.
    outage = Reporter(origin, token)
    chunks = [{"type": "response.created"}, {"type": "response.completed", "response": response}]
    with outage.attempt(RESPONSES, response["model"], stream=True, request_id="outage") as attempt:
        stream = attempt.watch(chunks)
        case.assertIs(next(stream), chunks[0])
        case.stop_redis(collector)
        case.assertEqual(list(stream), chunks[1:])
    case.assertTrue(outage.close(timeout=5))
    case.assertEqual((outage.dropped, outage.sent), (1, 0))
    case.assertEqual(db.execute("SELECT count(*) FROM requests WHERE request_id='outage'").fetchone()[0], 0)
    result["writer_pause"] = {"backlog": backlog, "recovered": len(saved), "remaining": case.redis.xlen(DIRECT_STREAM)}
    result["collector_outage"] = {"application_stream_completed": True, "dropped": outage.dropped}
    print(json.dumps(result, sort_keys=True))
    return int(bool(received != expected or len(rows) != len(expected) or result["unpriced"] or
                    result["within_five_minutes"] < ceil(0.999 * len(expected)) or
                    any(result["callback_p99_ms"][f"enabled_{metric}"] -
                        result["callback_p99_ms"][f"disabled_{metric}"] >= 10 for metric in ("first_chunk", "completed"))))


if __name__ == "__main__":
    fixture = WriterIntegration()
    try:
        fixture.setUp()
        raise SystemExit(run(fixture))
    finally:
        fixture.doCleanups()
