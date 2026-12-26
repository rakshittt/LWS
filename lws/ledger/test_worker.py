import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from argparse import ArgumentTypeError
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from redis import Redis

from .pilot_check import ledger_report, utc_timestamp
from lws.db import ROOT, connect, migrate
from .worker import (
    GROUP, HEARTBEAT, STREAM, acknowledge, create_group,
    persist_batch, read_event, run_writer,
)


def example_event(attempt_id="1234567890abcdef1234567890abcdef"):
    price_book = ROOT / "prices" / "v0.1.yaml"
    return {
        "schema_version": 1,
        "attempt_id": attempt_id,
        "request_id": attempt_id,
        "project_id": "local",
        "virtual_key_id": "local",
        "tags": {key: "unattributed" for key in ("customer", "feature", "team", "run_id", "env")},
        "provider": "openai",
        "provider_account": "default",
        "provider_request_id": "req_fixture",
        "endpoint": "/v1/responses",
        "requested_model": "gpt-5.4-mini",
        "served_model": "gpt-5.4-mini",
        "service_tier": "default",
        "stream": False,
        "started_at": "2026-12-05T13:00:00Z",
        "finished_at": "2026-12-05T13:00:01Z",
        "ttfb_us": 1000,
        "status": "completed",
        "http_status": 200,
        "usage": {"input_tokens": 2, "output_tokens": 1},
        "price_version": "2026-12-05.1",
        "price_sha256": hashlib.sha256(price_book.read_bytes()).hexdigest(),
        "cost_pico_usd": 6_000_000,
        "cost_status": "priced",
        "reservation": {
            "id": attempt_id,
            "state": "settled",
            "reserved_nano_usd": 300_004_500,
            "actual_nano_usd": 6000,
            "windows": [{"budget_id": "local-budget", "window": "2026-12"}],
            "soft_budgets": ["local-budget"],
        },
    }


class MetadataTests(unittest.TestCase):
    def test_allowlists_usage_and_rejects_conflicting_cost_status(self):
        event = example_event()
        event["usage"]["unexpected"] = "private"
        request, _ = read_event(json.dumps(event))
        self.assertEqual(request["usage"].obj, {"input_tokens": 2, "output_tokens": 1})
        event["cost_status"] = "unpriced"
        with self.assertRaises(ValueError):
            read_event(json.dumps(event))

    def test_cost_breakdown_must_reproduce_recorded_usage_and_amount(self):
        event = example_event()
        row, _ = read_event(json.dumps(event))
        self.assertIsNone(row["cost_evidence"])
        charges = [
            {"component": "input", "tokens": 2, "rate_pico_usd_per_token": 750_000, "cost_pico_usd": 1_500_000},
            {"component": "output", "tokens": 1, "rate_pico_usd_per_token": 4_500_000, "cost_pico_usd": 4_500_000},
        ]
        evidence = {"long_context": False, "charges": charges}
        event["cost_evidence"] = evidence | {"unknown": "private"}
        row, _ = read_event(json.dumps(event))
        self.assertEqual(row["cost_evidence"].obj, evidence)
        for field, value in (("tokens", 3), ("rate_pico_usd_per_token", 1), ("component", "reasoning")):
            with self.subTest(field=field):
                event["cost_evidence"] = evidence | {"charges": [charges[0] | {field: value}, charges[1]]}
                with self.assertRaises(ValueError):
                    read_event(json.dumps(event))

    def test_pilot_timestamps_must_use_utc(self):
        self.assertEqual(utc_timestamp("2026-12-05T13:00:00Z").isoformat(), "2026-12-05T13:00:00+00:00")
        for value in ("2026-12-05T13:00:00", "2026-12-05T13:00:00+05:30"):
            with self.subTest(value=value), self.assertRaisesRegex(ArgumentTypeError, "UTC offset"):
                utc_timestamp(value)


@unittest.skipUnless(os.environ.get("LWS_INTEGRATION") == "1", "set LWS_INTEGRATION=1")
class WriterIntegration(unittest.TestCase):
    def setUp(self):
        for binary in ("redis-server", "initdb", "pg_ctl"):
            if shutil.which(binary) is None:
                self.skipTest(f"{binary} is required")
        directory = tempfile.TemporaryDirectory(prefix="lws-ledger-", dir="/tmp")
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.postgres_dir = self.directory / "postgres"
        self.postgres_socket = self.directory / "pg"
        self.postgres_socket.mkdir()
        self.dsn = f"dbname=postgres host={self.postgres_socket} port=54993"
        subprocess.run(
            ["initdb", "-D", self.postgres_dir, "-A", "trust", "--no-locale", "--encoding=UTF8"],
            check=True, capture_output=True,
        )
        self.start_postgres()
        self.addCleanup(self.stop_postgres)
        redis_socket = self.directory / "redis.sock"
        process = subprocess.Popen(
            ["redis-server", "--port", "0", "--unixsocket", redis_socket,
             "--save", "", "--appendonly", "no", "--dir", self.directory],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self.stop_redis, process)
        self.redis_process = process
        self.redis = Redis(unix_socket_path=str(redis_socket), socket_connect_timeout=1, socket_timeout=2)
        self.addCleanup(self.redis.close)
        self.wait_for(lambda: redis_socket.exists())
        create_group(self.redis)
        with connect(self.dsn) as db:
            migrate(db)

    def start_postgres(self):
        subprocess.run(
            ["pg_ctl", "-D", self.postgres_dir, "-l", self.directory / "postgres.log",
             "-o", f"-k {self.postgres_socket} -c listen_addresses='' -p 54993",
             "-w", "-t", "10", "start"],
            check=True, capture_output=True,
        )

    def stop_postgres(self):
        subprocess.run(
            ["pg_ctl", "-D", self.postgres_dir, "-m", "fast", "-w", "stop"],
            check=False, capture_output=True,
        )

    @staticmethod
    def stop_redis(process):
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)

    def wait_for(self, check, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(0.05)
        self.fail("expected state not reached before timeout")

    def test_commit_then_reclaim_is_idempotent(self):
        event_id = self.redis.xadd(STREAM, {"event": json.dumps(example_event())})
        messages = self.redis.xreadgroup(GROUP, "crashed", {STREAM: ">"})[0][1]
        with connect(self.dsn) as db:
            self.assertEqual(persist_batch(db, ROOT / "prices", messages), [])
            first_delivery = db.execute("SELECT recorded_at FROM requests").fetchone()[0]
            self.assertIsNotNone(first_delivery)
            self.assertEqual(self.redis.xpending(STREAM, GROUP)["pending"], 1)
            _, recovered, *_ = self.redis.xautoclaim(STREAM, GROUP, "recovered", 0, "0-0")
            self.assertEqual(recovered[0][0], event_id)
            rejected = persist_batch(db, ROOT / "prices", recovered)
            acknowledge(self.redis, recovered, rejected)
            self.assertEqual(db.execute("SELECT count(*), sum(cost_pico_usd) FROM requests").fetchone(), (1, 6_000_000))
            self.assertEqual(db.execute("SELECT recorded_at, cost_evidence FROM requests").fetchone(), (first_delivery, None))
            self.assertEqual(db.execute("SELECT count(*) FROM reservations").fetchone(), (1,))
            self.assertEqual(db.execute("SELECT count(*) FROM price_versions").fetchone(), (1,))
            self.assertEqual(self.redis.xpending(STREAM, GROUP)["pending"], 0)

    @unittest.skipUnless(os.environ.get("LWS_COLLECTOR_BIN"), "set LWS_COLLECTOR_BIN to a local collector")
    def test_private_collector_recovery_and_cutover(self):
        from datetime import timezone
        from .direct import persist_direct
        from .worker import DIRECT_STREAM

        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
        now = datetime.now(timezone.utc).replace(microsecond=0)
        start, switch = now - timedelta(days=2), now - timedelta(days=1)
        db = self.enterContext(connect(self.dsn))
        db.execute("""
            INSERT INTO console_workspaces VALUES ('workspace','Local');
            INSERT INTO console_projects VALUES ('local','workspace','Local');
            INSERT INTO console_billing_scopes VALUES ('openai','proj_fixture','local');
            INSERT INTO reporting_feeds VALUES ('records','local','openai','proj_fixture','records'),
                                              ('sdk','local','openai','proj_fixture','sdk');
        """)
        db.execute("""
            INSERT INTO reporting_cutovers (project_id,provider,scope_id,feed_id,effective_at,selected_by)
            VALUES ('local','openai','proj_fixture','records',%s,'operator'),
                   ('local','openai','proj_fixture','sdk',%s,'operator')
        """, (start, switch))
        create_group(self.redis, DIRECT_STREAM)
        tokens = {"records": "record-fixture-" * 3, "sdk": "sdk-fixture-" * 3}
        feeds = [{"id": key, "project_id": "local", "provider": "openai", "scope_id": "proj_fixture",
                  "sha256": hashlib.sha256(value.encode()).hexdigest()} for key, value in tokens.items()]
        book = self.directory / "prices.yaml"
        book.write_text((ROOT / "prices/v0.1.yaml").read_text().replace("2026-12-05T", "2020-01-01T")
                        + (ROOT / "testdata/replay/original.yaml").read_text().split("models:\n")[1])
        log = self.enterContext((self.directory / "collector.log").open("w+b"))
        process = subprocess.Popen([os.environ["LWS_COLLECTOR_BIN"]], cwd=ROOT, stdout=log, stderr=log, env={
            "LWS_COLLECTOR_ADDR": f"127.0.0.1:{port}", "LWS_FEEDS_JSON": json.dumps(feeds),
            "GW_REDIS_URL": f"unix://{self.directory / 'redis.sock'}", "GW_PRICE_BOOK": str(book),
        })
        self.addCleanup(self.stop_redis, process)

        def available():
            if process.poll() is not None:
                self.fail("collector stopped early")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    return True
            except OSError:
                return False

        self.wait_for(available)
        def send(feed, events):
            request = Request(f"http://127.0.0.1:{port}/v1/usage-events", data=json.dumps(events).encode(),
                              headers={"Content-Type": "application/json", "Authorization": "Bearer " + tokens[feed]})
            with urlopen(request, timeout=3) as response:
                return json.load(response)

        def stamp(value):
            return value.isoformat().replace("+00:00", "Z")

        record = {"schema_version": 2, "attempt_id": "a" * 32, "request_id": "job",
                  "endpoint": "/v1/responses", "provider": "openai", "stream": False,
                  "requested_model": "gpt-5.4-mini", "served_model": "gpt-5.4-mini", "status": "ok",
                  "started_at": stamp(start), "finished_at": stamp(start + timedelta(seconds=1)),
                  "usage": {"input_tokens": 2, "output_tokens": 1}, "tags": {"feature": "summary"}}
        later = record | {"attempt_id": "b" * 32, "started_at": stamp(switch), "finished_at": stamp(switch)}
        self.assertEqual(send("sdk", [record, later]), ["queued", "queued"])
        self.assertEqual(send("records", [later, record, record, record | {"usage": None},
                                         record | {"attempt_id": "c" * 32},
                                         record | {"prompt": "secret-marker"},
                                         record | {"project_id": "outside"}]),
                         ["queued"] * 5 + ["rejected"] * 2)
        messages = self.redis.xreadgroup(GROUP, "crashed", {DIRECT_STREAM: ">"})[0][1]
        self.assertEqual(len(messages), 9)
        self.assertEqual(self.redis.xlen(STREAM), 0)
        rejected = persist_direct(db, self.directory, messages)
        self.assertEqual(len(rejected), 3)
        _, replay, *_ = self.redis.xautoclaim(DIRECT_STREAM, GROUP, "resumed", 0, "0-0")
        self.assertEqual(persist_direct(db, self.directory, replay), rejected)
        acknowledge(self.redis, replay, rejected, DIRECT_STREAM)
        self.assertEqual(self.redis.xlen(DIRECT_STREAM), 0)
        self.assertEqual(db.execute("""
            SELECT count(*), sum(cost_pico_usd), count(virtual_key_id), min(customer) FROM requests
        """).fetchone(), (3, 18_000_000, 0, "unattributed"))
        self.assertEqual(db.execute("SELECT count(*) FROM reservations").fetchone()[0], 0)
        self.assertEqual(db.execute("""
            SELECT id,recorded,previews,duplicates,conflicts,rejected FROM reporting_feed_health ORDER BY id
        """).fetchall(), [("records", 2, 1, 1, 1, 2), ("sdk", 1, 1, 0, 0, 0)])
        from io import StringIO
        from lws.billing.coverage import verify_manifest
        from lws.billing.ledger import freeze

        with db.transaction(force_rollback=True), db.cursor() as cursor:
            revision = freeze(cursor, ("local", "openai", "proj_fixture", start.date()), "direct:proj_fixture")
            manifest = "kind,attempt_id\nweb," + "a" * 32 + "\njob," + "c" * 32 + "\n"
            counts = verify_manifest(cursor, revision, StringIO(manifest))
            self.assertEqual((counts["recorded"], counts["missing_web"], counts["missing_job"],
                              counts["unexpected"], counts["duplicate_ids"]), (2, 0, 0, 0, 0))
            # Model a reused producer ID across two feeds. Even equal row
            # counts must expose the extra charge and the missing web call.
            cursor.execute("""
                UPDATE reporting_receipts SET feed_id='sdk', delivery_id=%s
                WHERE feed_id='records' AND delivery_id=%s
            """, ("c" * 32, "a" * 32))
            counts = verify_manifest(cursor, revision, StringIO(manifest))
            self.assertEqual((counts["recorded"], counts["missing_web"], counts["missing_job"],
                              counts["unexpected"], counts["duplicate_ids"]), (2, 1, 0, 0, 1))

        # Two sources report identical calls. The configured SDK owns this window.
        from sdks.python.lws import Reporter, RESPONSES
        origin = f"http://127.0.0.1:{port}"
        fixture = json.loads((ROOT / "testdata/replay/day.json").read_text())
        rows = []
        reporter = Reporter(origin, tokens["sdk"])
        for i, row in enumerate(fixture["attempts"]):
            usage = dict(row["usage"])
            if "cached_read_tokens" in usage:
                usage["input_tokens_details"] = {"cached_tokens": usage.pop("cached_read_tokens")}
            if "reasoning_tokens" in usage:
                usage["output_tokens_details"] = {"reasoning_tokens": usage.pop("reasoning_tokens")}
            with reporter.attempt(RESPONSES, row["served_model"], tags={"feature": "pilot"}) as attempt:
                reply = {"model": row["served_model"], "usage": usage, "output": "secret-marker"}
                self.assertIs(attempt.observe(reply), reply)
            rows.append({k: v for k, v in attempt.event.items() if k not in ("provider", "schema_version")})
        self.assertTrue(reporter.close())
        self.assertEqual(reporter.sent, 3)
        imported = subprocess.run([sys.executable, "-m", "sdks.python.import_records"],
                                  input="".join(json.dumps(row) + "\n" for row in rows), text=True,
                                  env={"LWS_FEED_TOKEN": tokens["records"], "LWS_COLLECTOR_ORIGIN": origin},
                                  capture_output=True, check=True, cwd=ROOT)
        self.assertEqual(json.loads(imported.stdout)["queued"], 3)
        if shutil.which("node"):
            subprocess.run(["node", "--experimental-strip-types", "--input-type=module", "-e", """
                import {Reporter, RESPONSES} from "./sdks/typescript/lws.ts";
                const reporter = new Reporter(process.env.ORIGIN, process.env.TOKEN);
                const response = {model: "gpt-5.4-mini", usage: {input_tokens: 2, output_tokens: 1}, output: "secret-marker"};
                const attempt = reporter.attempt(RESPONSES, response.model, {tags:{feature:"typescript"}});
                if (await attempt.run(async () => response) !== response) throw Error("response changed");
                if (!await reporter.close() || reporter.sent !== 1) throw Error("report failed");
            """], cwd=ROOT, env={"PATH": os.environ["PATH"], "TOKEN": tokens["sdk"], "ORIGIN": origin},
                           check=True, capture_output=True, timeout=10)
        messages += self.redis.xrange(DIRECT_STREAM)
        stop = threading.Event()
        writer = threading.Thread(target=run_writer, args=(self.redis, self.dsn, self.directory, stop),
                                  kwargs={"direct": True}, daemon=True)
        writer.start()
        try:
            self.wait_for(lambda: self.redis.xlen(DIRECT_STREAM) == 0)
            self.assertEqual(db.execute("""
                SELECT count(*), sum(cost_pico_usd) FROM requests WHERE feature='pilot'
            """).fetchone(), (3, 950_000_000_000_000))
            if shutil.which("node"):
                self.assertEqual(db.execute("SELECT cost_pico_usd FROM requests WHERE feature='typescript'").fetchone(),
                                 (6_000_000,))
        finally:
            stop.set()
            writer.join(5)
        log.seek(0)
        stored = b"".join(db.execute(f"SELECT coalesce(json_agg(t)::text,'') FROM {name} t").fetchone()[0].encode()
                           for name in ("requests", "reporting_receipts", "reporting_outcomes"))
        evidence = stored + log.read() + repr(messages).encode()
        for marker in ("secret-marker", *tokens.values()):
            self.assertNotIn(marker.encode(), evidence)

        # No database connection is needed for the collector to acknowledge a queued event.
        db.close()
        self.stop_postgres()
        try:
            self.assertEqual(send("sdk", [later]), ["queued"])
            self.assertEqual(self.redis.xlen(DIRECT_STREAM), 1)
        finally:
            self.start_postgres()
        self.stop_redis(self.redis_process)
        self.assertEqual(send("sdk", [later]), ["retry"])
        self.stop_redis(process)
        offline = Reporter(origin, tokens["sdk"])
        with offline.attempt(RESPONSES, "gpt-5.4-mini") as call:
            self.assertIs(call.observe(reply), reply)
        self.assertTrue(offline.close())
        self.assertEqual(offline.dropped, 1)

    def test_worker_recovers_after_postgres_outage(self):
        stop = threading.Event()
        ready_path = self.directory / "ready"
        thread = threading.Thread(
            target=run_writer, args=(self.redis, self.dsn, ROOT / "prices", stop),
            kwargs={"ready_path": ready_path}, daemon=True,
        )
        thread.start()
        try:
            self.wait_for(lambda: self.redis.exists(HEARTBEAT) and ready_path.exists())
            self.stop_postgres()
            self.redis.xadd(STREAM, {"event": json.dumps(example_event())})
            self.wait_for(lambda: not self.redis.exists(HEARTBEAT) and not ready_path.exists())
            self.assertEqual(self.redis.xlen(STREAM), 1)
            self.start_postgres()
            self.wait_for(lambda: self.redis.xlen(STREAM) == 0 and ready_path.exists())
        finally:
            stop.set()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertFalse(ready_path.exists())
        with connect(self.dsn) as db:
            self.assertEqual(db.execute("SELECT cost_status FROM requests").fetchone(), ("priced",))

    @unittest.skipUnless(os.environ.get("LWS_GATEWAY_BIN"), "set LWS_GATEWAY_BIN to a locally built gateway")
    def test_gateway_to_postgres(self):
        class Upstream(BaseHTTPRequestHandler):
            def do_POST(self):
                if (self.path != "/v1/responses" or self.headers.get("Authorization") != "Bearer provider-fixture"
                        or self.headers.get("X-Gw-Customer") is not None):
                    self.send_error(401)
                    return
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("X-Request-Id", "req_end_to_end")
                self.end_headers()
                self.wfile.write(
                    b'{"model":"gpt-5.4-mini","usage":{"input_tokens":10,"input_tokens_details":{"cached_tokens":2},'
                    b'"output_tokens":4,"output_tokens_details":{"reasoning_tokens":3}}}'
                )

            def log_message(self, *_):
                pass

        mock = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        upstream_thread = threading.Thread(target=mock.serve_forever, daemon=True)
        upstream_thread.start()
        self.addCleanup(mock.server_close)
        self.addCleanup(mock.shutdown)
        with socket.socket() as unused_port:
            unused_port.bind(("127.0.0.1", 0))
            port = unused_port.getsockname()[1]
        policies = self.directory / "budgets.json"
        policies.write_text(json.dumps([{
            "id": "local-hard-budget", "project_id": "local", "scope": "key", "value": "local",
            "window": "utc_day", "hard_nano_usd": 1_000_000_000, "fail_closed": True,
        }]))
        gateway = subprocess.Popen(
            [os.environ["LWS_GATEWAY_BIN"]], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={
                **os.environ, "GW_API_KEY": "gateway-fixture", "GW_KEYS_JSON": "", "ANTHROPIC_API_KEY": "",
                "OPENAI_API_KEY": "provider-fixture", "GW_OPENAI_URL": f"http://127.0.0.1:{mock.server_port}",
                "GW_LISTEN": f"127.0.0.1:{port}", "GW_BUDGETS_FILE": str(policies),
                "GW_PRICE_BOOK": str(ROOT / "prices/v0.1.yaml"),
                "GW_METRICS_TOKEN": "metrics-fixture",
                "GW_TAG_HMAC_KEY": "tag-pseudonymization-fixture",
                "GW_REDIS_URL": f"unix://{self.directory / 'redis.sock'}", "GW_SPOOL_DIR": str(self.directory / "spool"),
            },
        )
        self.addCleanup(self.stop_redis, gateway)
        stop = threading.Event()
        writer = threading.Thread(
            target=run_writer, args=(self.redis, self.dsn, ROOT / "prices", stop), daemon=True
        )
        writer.start()
        self.addCleanup(writer.join, 5)
        self.addCleanup(stop.set)
        address = f"http://127.0.0.1:{port}"

        def ready():
            if gateway.poll() is not None:
                self.fail("gateway exited before its health check")
            try:
                with urlopen(address + "/healthz", timeout=1) as response:
                    return response.status == 204
            except URLError:
                return False

        self.wait_for(ready)
        with urlopen(address + "/readyz", timeout=1) as response:
            self.assertEqual(response.status, 204)
        self.wait_for(lambda: self.redis.exists(HEARTBEAT))
        request = Request(
            address + "/v1/responses",
            data=b'{"model":"gpt-5.4-mini","input":"private prompt","max_output_tokens":4}',
            headers={"Authorization": "Bearer gateway-fixture", "Content-Type": "application/json",
                     "X-Gw-Customer": "customer-private", "X-Gw-Feature": "support",
                     "X-Gw-Env": "pilot", "X-Gw-Team": "platform", "X-Gw-Run-Id": "run-fixture"},
        )
        with urlopen(request, timeout=3) as response:
            self.assertEqual(response.headers["X-Request-Id"], "req_end_to_end")
        with connect(self.dsn) as db:
            self.wait_for(lambda: db.execute("SELECT count(*) FROM requests").fetchone()[0] == 1)
            tags, usage, cost, evidence, sha, provider_id, timely = db.execute(
                "SELECT ARRAY[customer, feature, env, team, run_id], usage, cost_pico_usd, cost_evidence, "
                "price_sha256, provider_request_id, recorded_at BETWEEN finished_at AND finished_at + interval '5 minutes' "
                "FROM requests"
            ).fetchone()
            self.assertTrue(all(tag.startswith("hmac:") for tag in tags))
            self.assertEqual(usage, {"input_tokens": 10, "cached_read_tokens": 2,
                                     "output_tokens": 4, "reasoning_tokens": 3})
            self.assertEqual(cost, 24_150_000)
            self.assertEqual(evidence, {"long_context": False, "charges": [
                {"component": "input", "tokens": 8, "rate_pico_usd_per_token": 750_000, "cost_pico_usd": 6_000_000},
                {"component": "cache_read", "tokens": 2, "rate_pico_usd_per_token": 75_000, "cost_pico_usd": 150_000},
                {"component": "output", "tokens": 4, "rate_pico_usd_per_token": 4_500_000, "cost_pico_usd": 18_000_000},
            ]})
            self.assertEqual(sha, example_event()["price_sha256"])
            self.assertEqual(provider_id, "req_end_to_end")
            self.assertTrue(timely)
            self.assertEqual(db.execute("SELECT state, actual_nano_usd FROM reservations").fetchone(), ("settled", 24150))
        with self.assertRaises(HTTPError) as unauthorized:
            urlopen(address + "/metrics", timeout=3)
        self.assertEqual(unauthorized.exception.code, 401)
        unauthorized.exception.close()
        scrape = Request(address + "/metrics", headers={"Authorization": "Bearer metrics-fixture"})
        with urlopen(scrape, timeout=3) as response:
            metrics = response.read().decode().splitlines()
        for sample in (
            "lws_gateway_forward_started_total 1", "lws_gateway_forward_finished_total 1",
            "lws_gateway_budget_unavailable_total 0",
            "lws_gateway_delivery_dropped_total 0", "lws_ledger_stream_available 1",
        ):
            self.assertIn(sample, metrics)

    def test_pilot_delivery_check_uses_isolated_drained_cohort(self):
        event = example_event()
        event.update(cost_status="missing_usage", cost_pico_usd=None, usage=None)
        del event["reservation"]
        out_of_scope = [
            {"project_id": "other"}, {"virtual_key_id": "other"}, {"provider_account": "other"},
            {"status": "gateway_error"}, {"provider": "anthropic"},
            {"started_at": "2026-12-05T12:59:58Z"},
        ]
        replay = [event] + [event | overrides | {"attempt_id": str(i) * 32}
                            for i, overrides in enumerate(out_of_scope, 1)]
        entries = [(f"{i}-0".encode(), {b"event": json.dumps(row).encode()}) for i, row in enumerate(replay, 1)]
        start = utc_timestamp("2026-12-05T13:00:00Z")
        end = start + timedelta(seconds=2)
        with connect(self.dsn) as db:
            self.assertEqual(persist_batch(db, ROOT / "prices", entries), [])
            db.execute("UPDATE requests SET recorded_at = finished_at + interval '5 minutes'")

            def check(forwarded=1, until=end):
                return ledger_report(db, "local", "local", "openai", "default", start, until, forwarded)

            report = check()
            self.assertTrue(report["passed"])
            self.assertEqual(report["recorded"], 1)
            self.assertEqual(report["missing_usage"], 1)
            self.assertEqual(report["unattributed_customer"], 1)
            db.execute("CREATE ROLE pilot_reader LOGIN")
            db.execute("GRANT SELECT ON requests TO pilot_reader")
            result = subprocess.run(
                [sys.executable, "-m", "lws.ledger.pilot_check", "--provider", "openai",
                 "--project", "local", "--key-id", "local", "--account", "default",
                 "--start", start.isoformat(), "--end", end.isoformat(), "--forwarded", "1"],
                cwd=ROOT, env={**os.environ, "LWS_DASHBOARD_DATABASE_URL": f"{self.dsn} user=pilot_reader"},
                check=True, capture_output=True, timeout=10,
            )
            self.assertEqual(json.loads(result.stdout), report | {
                "project": "local", "key_id": "local", "provider": "openai", "account": "default",
                "start_utc": start.isoformat(), "end_utc": end.isoformat(),
            })
            self.assertFalse(check(forwarded=2)["passed"])
            self.assertFalse(check(until=datetime.now(start.tzinfo))["window_ready"])
            self.assertEqual(check(until=end - timedelta(seconds=1))["finished_outside_window"], 1)
            db.execute("UPDATE requests SET recorded_at = recorded_at + interval '1 microsecond'")
            self.assertEqual(check()["recorded_within_five_minutes"], 0)
            self.assertFalse(check()["passed"])


if __name__ == "__main__":
    unittest.main()
