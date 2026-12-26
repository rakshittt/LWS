import http.client
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from psycopg.conninfo import make_conninfo

from lws.ledger.test_worker import example_event
from lws.db import ROOT, connect, migrate
from lws.ledger.worker import persist_batch

from .compare import LedgerScope, compare_day
from .providers import ANTHROPIC_ANALYTICS_BETA, ANTHROPIC_VERSION, BillingHTTP, DaySlice, ImportErrorCode, midnight
from .worker import BillingScope, fetch_report, run_import

FIRST = date(2026, 11, 18)
SECOND = date(2026, 11, 19)
THIRD = date(2026, 11, 20)
DAYS = DaySlice(FIRST, THIRD)
OPENAI = BillingScope("openai", "proj_fixture")
ANTHROPIC = BillingScope("anthropic", "wrkspc_fixture")
KEY = "local-fixture-key"
WATERMARK = "2026-11-20T04:00:00Z"
PROXY_TOKEN = "test-only-identity-proxy-credential-32"
PROXY_HEADERS = {"x-lws-proxy-token": PROXY_TOKEN, "x-lws-subject": "fixture-user"}


def signed_in_request():
    from fastapi import Request

    return Request({"type": "http", "headers": [(name.encode(), value.encode()) for name, value in PROXY_HEADERS.items()]})


@contextmanager
def console_server():
    import uvicorn

    from lws.console.dashboard import app

    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="off"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        running = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        running.start()
        try:
            yield listener.getsockname()
        finally:
            server.should_exit = True
            running.join(5)


def page(data, cursor=None, **extra):
    return {"data": data, "has_more": cursor is not None, "next_page": cursor, **extra}


def openai_bucket(start, end, value, scope_id=OPENAI.scope_id):
    return {
        "start_time": int(midnight(start).timestamp()),
        "end_time": int(midnight(end).timestamp()),
        "results": [] if value is None else [{"project_id": scope_id, "amount": {"value": value, "currency": "usd"}}],
    }


def anthropic_row(start, end, amount, list_amount):
    return {
        "starting_at": f"{start}T00:00:00Z", "ending_at": f"{end}T00:00:00Z",
        "group": {"workspace_id": ANTHROPIC.scope_id, "product": "messages_api", "actor": {"email": "ignored@example.test"}},
        "cost": {"amount": amount, "list_amount": list_amount, "currency": "USD", "requests": 3},
    }


class LoopbackHTTP(BillingHTTP):
    def __init__(self, address):
        self.address = address

    def connect(self, host):
        return http.client.HTTPConnection(*self.address, timeout=5)


class ProviderFixture:
    def __init__(self, testcase, *responses):
        self.requests = []
        script = iter(responses)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler):
                self.requests.append((urlsplit(handler.path), handler.headers))
                status, payload = next(script, (500, {"error": "unexpected request"}))
                body = json.dumps(payload).encode()
                handler.send_response(status)
                handler.send_header("Content-Type", "application/json")
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                handler.wfile.write(body)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        testcase.addCleanup(server.server_close)
        testcase.addCleanup(thread.join, 5)
        testcase.addCleanup(server.shutdown)
        self.http = LoopbackHTTP(server.server_address)


class ProviderReplayTests(unittest.TestCase):
    def test_openai_pagination_and_exact_usd(self):
        fixture = ProviderFixture(
            self,
            (200, {"id": OPENAI.scope_id}),
            (200, page([openai_bucket(FIRST, SECOND, 0.060000000000001)], "cursor +/")),
            (200, page([openai_bucket(SECOND, THIRD, 0)])),
        )
        report = fetch_report(fixture.http, OPENAI, KEY, DAYS)
        self.assertEqual(report.days[FIRST].amount_usd, Decimal("0.060000000000001"))
        self.assertEqual(report.days[SECOND].amount_usd, Decimal("0"))
        self.assertIsNone(report.data_refreshed_at)
        lookup, first, following = fixture.requests
        self.assertEqual(lookup[0].path, f"/v1/organization/projects/{OPENAI.scope_id}")
        self.assertEqual(lookup[1]["Authorization"], f"Bearer {KEY}")
        self.assertEqual(first[0].path, "/v1/organization/costs")
        query = parse_qs(first[0].query)
        self.assertEqual(query["project_ids"], [OPENAI.scope_id])
        self.assertEqual(query["group_by"], ["project_id"])
        self.assertEqual(query["bucket_width"], ["1d"])
        self.assertEqual(parse_qs(following[0].query), query | {"page": ["cursor +/"]})

    def test_anthropic_fractional_cents_discount_scope_and_freshness(self):
        fixture = ProviderFixture(
            self,
            (200, {"id": ANTHROPIC.scope_id}),
            (200, page([anthropic_row(FIRST, SECOND, "41280.000001", "51600.000000")],
                       "next", data_refreshed_at=WATERMARK)),
            (200, page([anthropic_row(SECOND, THIRD, "0.000001", "0.000001")],
                       data_refreshed_at=WATERMARK)),
        )
        report = fetch_report(fixture.http, ANTHROPIC, KEY, DAYS)
        self.assertEqual(report.days[FIRST].amount_usd, Decimal("412.80000001"))
        self.assertEqual(report.days[FIRST].list_amount_usd, Decimal("516"))
        self.assertEqual(report.days[SECOND].amount_usd, Decimal("0.00000001"))
        self.assertEqual(report.data_refreshed_at, datetime.fromisoformat(WATERMARK))
        lookup, first, following = fixture.requests
        self.assertEqual(lookup[0].path, f"/v1/organizations/workspaces/{ANTHROPIC.scope_id}")
        self.assertEqual(first[0].path, "/v1/organizations/analytics/cost")
        self.assertEqual(first[1]["anthropic-version"], ANTHROPIC_VERSION)
        self.assertEqual(first[1]["anthropic-beta"], ANTHROPIC_ANALYTICS_BETA)
        query = parse_qs(first[0].query)
        self.assertEqual(query["workspace_ids[]"], [ANTHROPIC.scope_id])
        self.assertEqual(query["products[]"], ["messages_api"])
        self.assertEqual(query["group_by[]"], ["workspace_id", "product"])
        self.assertEqual(parse_qs(following[0].query), query | {"page": ["next"]})

    def test_empty_response_stays_missing_and_scope_must_be_verified(self):
        fixture = ProviderFixture(
            self, (200, {"id": ANTHROPIC.scope_id}), (200, page([], data_refreshed_at=None)),
        )
        self.assertEqual(fetch_report(fixture.http, ANTHROPIC, KEY, DAYS).days, {})
        bad = ProviderFixture(self, (200, {"id": "proj_other"}), (200, page([])))
        with self.assertRaisesRegex(ImportErrorCode, "^scope_unverified$"):
            fetch_report(bad.http, OPENAI, KEY, DAYS)
        self.assertEqual(len(bad.requests), 1)

    def test_rejects_wrong_scope_and_repeated_cursor(self):
        bad = ProviderFixture(
            self, (200, {"id": OPENAI.scope_id}),
            (200, page([openai_bucket(FIRST, SECOND, 10, "proj_other")])),
        )
        with self.assertRaisesRegex(ImportErrorCode, "^scope_unverified$"):
            fetch_report(bad.http, OPENAI, KEY, DAYS)
        bad = ProviderFixture(
            self, (200, {"id": OPENAI.scope_id}),
            (200, page([], "repeat")), (200, page([], "repeat")),
        )
        with self.assertRaisesRegex(ImportErrorCode, "^invalid_pagination$"):
            fetch_report(bad.http, OPENAI, KEY, DAYS)

    def test_rejects_anthropic_snapshot_change_between_pages(self):
        fixture = ProviderFixture(
            self, (200, {"id": ANTHROPIC.scope_id}),
            (200, page([], "cursor", data_refreshed_at=WATERMARK)),
            (200, page([], data_refreshed_at="2026-11-20T08:00:00Z")),
        )
        with self.assertRaisesRegex(ImportErrorCode, "^provider_snapshot_changed$"):
            fetch_report(fixture.http, ANTHROPIC, KEY, DAYS)


class ComparisonTests(unittest.TestCase):
    def test_threshold_is_strict_in_both_directions(self):
        for amount, status in (
            ("97.99", "over_threshold"), ("98", "within_threshold"),
            ("100", "within_threshold"), ("102", "within_threshold"), ("102.01", "over_threshold"),
        ):
            with self.subTest(amount=amount):
                result = compare_day(
                    "openai", FIRST, Decimal("100"), Decimal(amount), {"priced": 1}, midnight(THIRD), None,
                )
                self.assertEqual(result.status, status)

    def test_data_readiness_and_zero_baseline(self):
        fetched_at = midnight(THIRD)
        for provider, received, watermark, status in (
            ("openai", fetched_at - timedelta(seconds=1), None, "provisional"),
            ("anthropic", fetched_at, midnight(FIRST), "provisional"),
            ("anthropic", fetched_at, midnight(SECOND), "zero_baseline_mismatch"),
            ("openai", fetched_at, None, "zero_baseline_mismatch"),
        ):
            with self.subTest(provider=provider, status=status):
                result = compare_day(provider, FIRST, Decimal(0), Decimal(1), {"priced": 1}, received, watermark)
                self.assertEqual(result.status, status)
                self.assertIsNone(result.gap_ratio)

    def test_unavailable_and_adjusted_totals_never_flag_a_gap(self):
        for billed, ledger, counts, status in (
            (None, Decimal(98), {"priced": 1}, "provider_missing"),
            (Decimal(100), None, {}, "ledger_missing"),
            (Decimal(100), None, {"missing_usage": 1}, "ledger_unpriced"),
            (Decimal(-1), Decimal(98), {"priced": 1}, "provider_adjustment"),
        ):
            with self.subTest(status=status):
                result = compare_day("openai", FIRST, billed, ledger, counts, midnight(THIRD), None)
                self.assertEqual(result.status, status)
                self.assertIsNone(result.gap_ratio)


@unittest.skipUnless(os.environ.get("LWS_INTEGRATION") == "1", "set LWS_INTEGRATION=1")
class PostgresReplayTests(unittest.TestCase):
    def setUp(self):
        for binary in ("initdb", "pg_ctl"):
            if shutil.which(binary) is None:
                self.skipTest(f"{binary} is required")
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix="lws-recon-", dir="/tmp"))
        self.directory = Path(directory)
        self.data = self.directory / "pg"
        subprocess.run(
            ["initdb", "-D", self.data, "-A", "trust", "--no-locale", "--encoding=UTF8"],
            capture_output=True, check=True,
        )
        self.addCleanup(self.stop_postgres)
        subprocess.run(
            ["pg_ctl", "-D", self.data, "-l", self.directory / "postgres.log",
             "-o", f"-k {self.directory} -c listen_addresses='' -p 54994", "-w", "-t", "10", "start"],
            capture_output=True, check=True,
        )
        self.dsn = f"dbname=postgres host={self.directory} port=54994"
        self.db = self.enterContext(connect(self.dsn))
        migrate(self.db)
        migrate(self.db)

    def stop_postgres(self):
        subprocess.run(
            ["pg_ctl", "-D", self.data, "-m", "fast", "-w", "stop"],
            capture_output=True, check=False,
        )

    def test_openai_replay_updates_exact_amount_and_preserves_on_partial_fetch(self):
        first_fixture = ProviderFixture(
            self, (200, {"id": OPENAI.scope_id}),
            (200, page([openai_bucket(FIRST, SECOND, 1.125), openai_bucket(SECOND, THIRD, None)])),
        )
        first = run_import(self.db, OPENAI, KEY, DAYS, http=first_fixture.http)
        self.assertEqual(self.daily_costs(), [
            (FIRST, Decimal("1.125"), None, first), (SECOND, None, None, first),
        ])

        failed = ProviderFixture(
            self, (200, {"id": OPENAI.scope_id}),
            (200, page([openai_bucket(FIRST, SECOND, 999)], "cursor")),
            (503, {"error": f"body includes {KEY}"}),
        )
        with self.assertRaisesRegex(ImportErrorCode, "^provider_http_503$"):
            run_import(self.db, OPENAI, KEY, DAYS, http=failed.http)
        self.assertEqual(self.daily_costs()[0], (FIRST, Decimal("1.125"), None, first))
        status = self.db.execute(
            "SELECT status, error_code FROM reconciliation_runs ORDER BY id DESC LIMIT 1",
        ).fetchone()
        self.assertEqual(status, ("failed", "provider_http_503"))

        revised = ProviderFixture(
            self, (200, {"id": OPENAI.scope_id}), (200, page([openai_bucket(FIRST, SECOND, 0)])),
        )
        updated = run_import(self.db, OPENAI, KEY, DAYS, http=revised.http)
        self.assertEqual(self.daily_costs(), [
            (FIRST, Decimal("0"), None, updated), (SECOND, None, None, updated),
        ])

        absent = ProviderFixture(self, (200, {"id": OPENAI.scope_id}), (200, page([])))
        run_import(self.db, OPENAI, KEY, DAYS, http=absent.http)
        self.assertEqual(self.daily_costs()[0], (FIRST, Decimal("0"), None, updated))

    def test_anthropic_persists_only_scoped_costs_and_watermark(self):
        fixture = ProviderFixture(
            self, (200, {"id": ANTHROPIC.scope_id}),
            (200, page([anthropic_row(FIRST, SECOND, "41280.000001", "51600")],
                       data_refreshed_at=WATERMARK)),
        )
        run_id = run_import(self.db, ANTHROPIC, KEY, DAYS, http=fixture.http)
        self.assertEqual(self.daily_costs(), [
            (FIRST, Decimal("412.80000001"), Decimal("516"), run_id), (SECOND, None, None, run_id),
        ])
        rows = self.db.execute(
            "SELECT DISTINCT provider, scope_id, data_refreshed_at, currency, cost_basis FROM provider_daily_costs",
        ).fetchall()
        self.assertEqual(rows, [(
            "anthropic", ANTHROPIC.scope_id, datetime.fromisoformat(WATERMARK),
            "USD", "messages_post_discount_pre_credit",
        )])

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "install the admin extra")
    def test_versioned_import_replays_for_both_providers(self):
        from fastapi import HTTPException
        from lws.console.dashboard import BillingQuery, billing_history

        with self.console_environment():
            self.db.execute("INSERT INTO console_projects VALUES ('other', 'local-workspace', 'Other project')")
            for scope, digit in ((OPENAI, 1), (ANTHROPIC, 3)):
                with self.subTest(provider=scope.provider):
                    anthropic = scope.provider == "anthropic"
                    self.write_attempt(str(digit), 98_000_000_000_000, "fixture", provider=scope.provider)
                    mapping = LedgerScope("fixture", FIRST)

                    def replay(usd, watermark=WATERMARK, *, fail=False, adjustment=False):
                        def bucket(start, end, amount):
                            if anthropic:
                                return anthropic_row(start, end, str(Decimal(str(amount)).scaleb(2)), "12000")
                            return openai_bucket(start, end, amount)

                        rows = [bucket(FIRST, SECOND, usd)] if usd is not None else []
                        if adjustment:
                            rows.append(bucket(SECOND, THIRD, -1))
                        metadata = {"data_refreshed_at": watermark} if anthropic else {}
                        responses = [(200, {"id": scope.scope_id}), (200, page(rows, "next" if fail else None, **metadata))]
                        if fail:
                            responses.append((503, {"error": "failed second page"}))
                        fixture = ProviderFixture(self, *responses)
                        return run_import(self.db, scope, KEY, DAYS, ledger=mapping, http=fixture.http)

                    def history(run=None, project="local", day=FIRST):
                        options = BillingQuery(provider=scope.provider, scope_id=scope.scope_id, day=day,
                                               project=project, run_id=run)
                        response = billing_history(signed_in_request(), options)
                        return json.loads(response.body)

                    first = replay(100)
                    original = history()["selected_revision"]
                    self.assertEqual(Decimal(original["gap_ratio"]), Decimal("0.02"))
                    self.assertEqual(original["comparison_status"], "within_threshold")
                    self.assertEqual(Decimal(original["ledger_unattributed_usd"]), Decimal(98))

                    self.write_attempt(str(digit + 1), 10_000_000_000, "fixture", provider=scope.provider,
                                       customer="Acme")
                    late = replay(100.02, "2026-11-21T04:00:00Z")
                    with self.assertRaisesRegex(ImportErrorCode, "^provider_http_503$"):
                        replay(999, "2026-11-22T04:00:00Z", fail=True)
                    after_failure = history()
                    self.assertEqual([row["run_id"] for row in after_failure["revisions"]], [str(late), str(first)])
                    chosen = after_failure["selected_revision"]
                    self.assertEqual((chosen["run_id"], chosen["latest_status"], chosen["comparison_status"]),
                                     (str(late), "failed", "over_threshold"))
                    self.assertEqual((Decimal(chosen["amount_usd"]), Decimal(chosen["ledger_usd"]),
                                      Decimal(chosen["difference_usd"])), (Decimal("100.02"), Decimal("98.01"), Decimal("2.01")))
                    self.assertEqual((chosen["ledger_attempts"], chosen["ledger_priced_attempts"], chosen["provider_requests"]),
                                     (2, 2, 3 if anthropic else None))

                    zero = replay(0, "2026-11-22T04:00:00Z", adjustment=True)
                    current = history()["selected_revision"]
                    self.assertEqual((current["run_id"], Decimal(current["amount_usd"]), current["gap_ratio"],
                                      current["comparison_status"]), (str(zero), Decimal(0), None, "zero_baseline_mismatch"))
                    adjustment = history(day=SECOND)["selected_revision"]
                    self.assertEqual((Decimal(adjustment["amount_usd"]), adjustment["comparison_status"]),
                                     (Decimal(-1), "provider_adjustment"))

                    # Preserve a complete revision even when it cannot replace the current amount.
                    ignored = replay(7 if anthropic else None, WATERMARK)
                    payload = history()
                    self.assertEqual(payload["selected_revision"]["run_id"], str(zero))
                    self.assertEqual(payload["revisions"][0]["run_id"], str(ignored))
                    self.assertFalse(payload["revisions"][0]["is_current"])
                    pinned = history(first)["selected_revision"]
                    self.assertEqual((pinned["amount_usd"], pinned["ledger_usd"], pinned["gap_ratio"], pinned["fetched_at"]),
                                     (original["amount_usd"], original["ledger_usd"], original["gap_ratio"], original["fetched_at"]))
                    with self.assertRaises(HTTPException) as cross_project:
                        history(first, project="other")
                    self.assertEqual(cross_project.exception.status_code, 404)

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "install the admin extra")
    def test_primary_billing_source_through_console(self):
        from lws.console.console_data import report_rows
        from psycopg.rows import dict_row

        with self.console_environment(), patch.dict(os.environ, {
            "LWS_BILLING_DATABASE_URL": f"{self.dsn} user=billing_fixture"
        }), console_server() as address:
            self.db.execute("""
                CREATE ROLE billing_fixture LOGIN;
                GRANT SELECT ON console_workspaces, console_projects, console_memberships, console_project_access,
                    console_billing_scopes, reporting_feeds TO billing_fixture;
                GRANT SELECT, INSERT ON billing_source_selections, reporting_cutovers, reconciliation_ledger_scopes,
                    reconciliation_runs, provider_daily_cost_revisions, daily_ledger_comparison_revisions TO billing_fixture;
                GRANT SELECT, INSERT ON ledger_revisions, ledger_members, ledger_comparisons TO billing_fixture;
                GRANT SELECT (provider,provider_account,project_id,start_day_utc,cost_status,cost_pico_usd,customer,finished_at,
                              attempt_id,price_version,price_sha256,cost_evidence)
                    ON requests TO billing_fixture;
                INSERT INTO reporting_feeds VALUES ('known','local','anthropic','wrkspc_fixture','records');
            """)
            base = {"workspace": "local-workspace", "project": "local"}
            target = base | {"provider": OPENAI.provider, "scope_id": OPENAI.scope_id}
            csv_data = (ROOT / "testdata/billing/openai.csv").read_bytes()

            def call(path, body=None, *, expected=200, headers=None):
                connection = http.client.HTTPConnection(*address, timeout=5)
                try:
                    content = "text/csv" if isinstance(body, bytes) else "application/json"
                    auth = PROXY_HEADERS | {"x-lws-billing": "1", "Content-Type": content}
                    if headers is not None:
                        auth = headers
                    connection.request("POST" if body is not None else "GET", path if path.startswith("/api/") else "/api/billing/" + path,
                                       json.dumps(body) if isinstance(body, dict) else body, headers=auth)
                    response = connection.getresponse()
                    raw = response.read()
                    self.assertEqual(response.status, expected, raw[:180])
                    self.assertNotIn(b"secret-marker", raw)
                    return json.loads(raw)
                finally:
                    connection.close()

            def current():
                with self.db.cursor(row_factory=dict_row) as cursor:
                    rows = report_rows(cursor, "local", FIRST, FIRST, "openai")
                    self.assertEqual(len(rows), 1)
                    return rows[0]

            def sync(fail=False):
                pages = [(200, {"id": OPENAI.scope_id}),
                         (200, page([openai_bucket(FIRST, SECOND, 999 if fail else 1000)], "next" if fail else None))]
                if fail:
                    pages.append((503, {}))
                return run_import(self.db, OPENAI, KEY, DAYS, ledger=LedgerScope("fixture", FIRST),
                                  http=ProviderFixture(self, *pages).http)

            def upload(data):
                preview = call("imports/preview?" + urlencode(target), data)
                confirm = "imports/" + preview["preview_id"] + "/confirm?" + urlencode(target)
                call(confirm, data.replace(b"1040.00", b"1000.00"), expected=409)
                saved = call(confirm, data)
                self.assertFalse(saved["duplicate"])
                self.assertEqual(call(confirm, data), saved | {"duplicate": True})
                return saved["run_id"]

            def choose(source, version, expected=200):
                return call("sources", target | {"source": source, "effective_from": str(FIRST), "version": version},
                            expected=expected)

            activate = "/api/feeds/known/activate"
            cutover = datetime.now(timezone.utc).replace(hour=12, minute=0) + timedelta(days=2)
            change = base | {"effective_at": cutover.isoformat()}
            call(activate, base | {"effective_at": midnight(FIRST).isoformat()}, expected=422)
            call(activate, change)
            call(activate, change, expected=409)
            self.assertEqual(self.db.execute(
                "SELECT effective_from_utc FROM reconciliation_ledger_scopes WHERE provider='anthropic'"
            ).fetchone()[0], cutover.date() + timedelta(days=1))
            self.assertEqual(call("/api/feeds?" + urlencode(base))["feeds"][0]["id"], "known")
            preview_path = "imports/preview?" + urlencode(target)
            call(preview_path, csv_data, headers=PROXY_HEADERS | {"Content-Type": "text/csv"}, expected=403)
            call(preview_path, b"x" * 65537, expected=413)
            call(preview_path, csv_data.replace(b"proj_fixture", b"proj_secret-marker"), expected=422)
            call("imports/preview?" + urlencode(target | {"project": "outside"}), csv_data, expected=403)
            call("imports/preview?" + urlencode(target | {"scope_id": "proj_other"}), csv_data, expected=403)
            self.assertEqual(self.db.execute("SELECT count(*) FROM reconciliation_runs").fetchone()[0], 0)
            csv_run = upload(csv_data)
            self.assertTrue(current()["primary_missing"])
            self.assertIsNone(current()["amount_usd"])
            self.assertEqual(self.daily_costs(), [])
            self.assertTrue(call("sources?" + urlencode(base))["can_manage"])
            self.write_attempt("5", 990_000_000_000_000, "fixture")
            api = sync()
            row = current()
            self.assertEqual((row["amount_usd"], row["source_difference_usd"], row["comparison_status"]),
                             (1000, 40, "within_threshold"))
            self.assertEqual(row["run_id"], str(api))
            with self.assertRaisesRegex(ImportErrorCode, "provider_http_503"):
                sync(fail=True)
            self.assertEqual((current()["amount_usd"], current()["latest_status"]), (1000, "failed"))
            choice = choose("csv", 0)
            choose("api", 0, expected=409)
            row = current()
            self.assertEqual((row["run_id"], row["amount_usd"], row["source_difference_usd"]), (csv_run, 1040, 40))
            self.assertIsNone(row["ledger_usd"])  # No call mapping existed at first import.
            second = upload(csv_data.replace(b"20T00", b"21T00"))
            upload(csv_data.replace(b"2026-11-20T00:00:00Z", b""))
            self.assertEqual(current()["run_id"], second)
            self.assertEqual((current()["difference_usd"], current()["comparison_status"]), (50, "over_threshold"))
            choose("api", choice["version"])
            self.assertEqual(current()["amount_usd"], 1000)
            self.assertEqual(self.db.execute("SELECT count(*) FROM reconciliation_runs WHERE source='csv'").fetchone()[0], 3)

            # Reverse arrival order on the other provider. The API reports cents.
            fixture = ProviderFixture(self, (200, {"id": ANTHROPIC.scope_id}),
                                      (200, page([anthropic_row(FIRST, SECOND, "100000", "100000")],
                                                 data_refreshed_at=WATERMARK)))
            run_import(self.db, ANTHROPIC, KEY, DAYS, http=fixture.http)
            target = base | {"provider": ANTHROPIC.provider, "scope_id": ANTHROPIC.scope_id}
            upload((ROOT / "testdata/billing/anthropic.csv").read_bytes())
            with self.db.cursor(row_factory=dict_row) as cursor:
                row, = report_rows(cursor, "local", FIRST, FIRST, "anthropic")
                self.assertEqual((row["amount_usd"], row["source_difference_usd"], row["ledger_usd"]),
                                 (1000, 40, None))
            self.db.execute("UPDATE console_memberships SET role='viewer' WHERE subject='fixture-user'")
            call(preview_path, csv_data, expected=403)
            choose("csv", 2, expected=403)

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "install the admin extra")
    def test_pinned_comparison_after_late_event_without_refresh(self):
        from fastapi import HTTPException
        from lws.console.dashboard import BillingQuery, ConsoleQuery, billing_history, console_snapshot
        from .ledger import refresh_day

        with self.console_environment(), patch("lws.console.dashboard.datetime") as clock:
            clock.now.return_value = midnight(THIRD)
            self.db.execute("GRANT SELECT ON requests TO lws_console_fixture")
            self.db.execute("INSERT INTO console_projects VALUES ('other','local-workspace','Other')")
            self.write_attempt("1", 950_000_000_000_000, "fixture")
            fixture = ProviderFixture(self, (200, {"id": OPENAI.scope_id}), (200, page([openai_bucket(FIRST, SECOND, 1000)])))
            run = run_import(self.db, OPENAI, KEY, DAYS, ledger=LedgerScope("fixture", FIRST), http=fixture.http)

            def report(comparison_id=None):
                options = BillingQuery(provider="openai", scope_id=OPENAI.scope_id, day=FIRST, project="local",
                                       run_id=run, comparison_id=comparison_id)
                return json.loads(billing_history(signed_in_request(), options).body)

            def calls(revision, project="local"):
                options = ConsoleQuery(view="requests", project=project, ledger_revision=revision, start=FIRST, end=FIRST)
                return json.loads(console_snapshot(signed_in_request(), options).body)

            original = report()["selected_revision"]
            self.assertEqual(Decimal(original["gap_ratio"]), Decimal("0.05"))
            self.write_attempt("2", 40_000_000_000_000, "fixture", customer="A")
            self.write_attempt("3", None, "fixture")
            with self.db.transaction(), self.db.cursor() as cursor:
                key = ("local", "openai", OPENAI.scope_id, FIRST)
                revision = refresh_day(cursor, key)
                self.assertEqual(refresh_day(cursor, key), revision)
            changed = report()
            self.assertEqual(len(changed["comparisons"]), 2)
            latest = changed["selected_revision"]
            self.assertEqual((latest["ledger_revision"], latest["unresolved_attempts"]), (str(revision), 1))
            self.assertEqual(Decimal(latest["gap_ratio"]), Decimal("0.01"))
            old = report(original["comparison_id"])["selected_revision"]
            self.assertFalse(old["is_current"])
            self.assertEqual((old["ledger_usd"], old["ledger_attempts"]), (original["ledger_usd"], 1))
            self.assertEqual(calls(old["ledger_revision"])["request_totals"]["cost"], "950000000000000")
            self.assertEqual(calls(revision)["request_totals"]["requests"], 3)
            from io import StringIO
            from .coverage import verify_manifest
            manifest = StringIO("kind,attempt_id\nweb," + "1" * 32 + "\njob," + "4" * 32 + "\n")
            with self.db.cursor() as cursor:
                counts = verify_manifest(cursor, revision, manifest)
                self.assertEqual((counts["missing_job"], counts["missing_web"], counts["unexpected"]), (1, 0, 2))
            with self.assertRaises(HTTPException) as denied:
                calls(revision, project="other")
            self.assertEqual(denied.exception.status_code, 404)
            self.assertEqual(self.db.execute("SELECT count(*) FROM reconciliation_runs").fetchone()[0], 1)

    def test_balanced_dollars_do_not_prove_job_coverage(self):
        from io import StringIO
        from .coverage import verify_manifest

        with self.console_environment(), self.db.cursor() as cursor:
            # The web charge is $80 too high and the $80 job is missing.
            self.write_attempt("1", 1_000 * 10**12, "fixture")
            fixture = ProviderFixture(self, (200, {"id": OPENAI.scope_id}),
                                      (200, page([openai_bucket(FIRST, SECOND, 1000)])))
            run_import(self.db, OPENAI, KEY, DAYS, ledger=LedgerScope("fixture", FIRST), http=fixture.http)
            revision, difference = cursor.execute("""
                SELECT revision_id, difference_usd FROM ledger_comparisons WHERE day_utc=%s
            """, (FIRST,)).fetchone()
            self.assertEqual(difference, 0)
            source = StringIO("kind,attempt_id\nweb," + "1"*32 + "\njob," + "2"*32 + "\n")
            self.assertEqual(verify_manifest(cursor, revision, source), {
                "expected": 2, "expected_web": 1, "expected_job": 1, "recorded": 1,
                "missing_web": 0, "missing_job": 1, "unexpected": 0, "duplicate_ids": 0,
            })

    def test_local_coverage_record_is_scoped_and_pinned(self):
        import sys
        from fastapi import HTTPException
        from psycopg.rows import dict_row
        from lws.console.console_data import billing_revision
        from lws.console.dashboard import render_row
        from lws.console.issue_evidence import snapshot_billing
        from lws.console.spend_issues import BillingSource

        with self.console_environment():
            self.write_attempt("1", 1000 * 10**12, "fixture")
            fixture = ProviderFixture(self, (200, {"id": OPENAI.scope_id}),
                                      (200, page([openai_bucket(FIRST, SECOND, 1000)])))
            run_id = run_import(self.db, OPENAI, KEY, DAYS, ledger=LedgerScope("fixture", FIRST), http=fixture.http)
            self.db.execute("""
                CREATE ROLE coverage_fixture LOGIN;
                GRANT SELECT ON reconciliation_ledger_scopes,console_billing_scopes,provider_daily_costs,
                    billing_csv_heads,billing_source_selections,provider_daily_cost_revisions,reconciliation_runs
                    TO coverage_fixture;
                GRANT SELECT, INSERT ON ledger_comparisons,ledger_revisions,ledger_members,ledger_coverage_checks
                    TO coverage_fixture;
                GRANT SELECT (provider,provider_account,project_id,start_day_utc,cost_status,cost_pico_usd,customer,
                    finished_at,attempt_id,price_version,price_sha256,cost_evidence) ON requests TO coverage_fixture;
                GRANT SELECT (start_day_utc,attempt_id,delivery_id) ON reporting_receipts TO coverage_fixture;
            """)
            path = self.directory / "manifest.csv"
            manifest = "kind,attempt_id\nweb," + "1"*32 + "\njob," + "2"*32 + "\n"

            def check(content, *, status=1, save=True, project="local"):
                path.write_text(content)
                command = [sys.executable, "-m", "lws.billing.recompare", project, "openai",
                           OPENAI.scope_id, str(FIRST), "--manifest", str(path)]
                if save:
                    command.append("--record-coverage")
                result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=10,
                                        env={"DATABASE_URL": make_conninfo(self.dsn, user="coverage_fixture")})
                self.assertEqual(result.returncode, status, result.stderr[:200])
                for marker in ("1"*32, "2"*32, "private-marker"):
                    self.assertNotIn(marker, result.stderr + result.stdout)
                return json.loads(result.stdout) if result.stdout else None

            key = ("local", "openai", OPENAI.scope_id, FIRST)
            with connect(os.environ["LWS_DASHBOARD_DATABASE_URL"]) as reader, reader.cursor(row_factory=dict_row) as cursor:
                self.assertIsNone(check(manifest, save=False)["coverage_check_id"])
                self.assertEqual(billing_revision(cursor, *key)["coverage_status"], "unverified")
                check(manifest + "job,private-marker\n", status=2)
                check(manifest + "job," + "1"*32 + "\n", status=2)
                check(manifest, project="other", status=2)
                self.assertEqual(self.db.execute("SELECT count(*) FROM ledger_coverage_checks").fetchone()[0], 0)
                first = check(manifest)
                self.assertEqual(check(manifest), first)
                day = billing_revision(cursor, *key)
                self.assertEqual((day["difference_usd"], day["comparison_status"], day["coverage_status"]),
                                 (0, "within_threshold", "mismatch"))
                self.assertIn("Jobs missing 1 of 1", render_row(day))
                receipt = day["coverage_check"]
                self.assertEqual(receipt["id"], str(first["coverage_check_id"]))
                self.assertEqual((receipt["missing_job"], receipt["missing_web"]), (1, 0))
                source = BillingSource(kind="billing_gap", finding="coverage", provider="openai",
                                       scope_id=OPENAI.scope_id, day=FIRST, run_id=run_id,
                                       comparison_id=day["comparison_id"], coverage_check_id=receipt["id"])
                saved = snapshot_billing(cursor, "local", source)
                self.assertNotIn("2"*32, str(saved))
                with self.assertRaises(HTTPException) as denied:
                    snapshot_billing(cursor, "other", source)
                self.assertEqual(denied.exception.status_code, 404)
                self.assertIsNone(billing_revision(cursor, "other", *key[1:]))

                # Change the operator evidence on the same ledger. Stale issue forms must refresh.
                revised = check(manifest.split("job,")[0], status=0)
                self.assertNotEqual(revised["coverage_check_id"], first["coverage_check_id"])
                self.assertEqual(billing_revision(cursor, *key)["coverage_status"], "matched")
                with self.assertRaises(HTTPException) as stale:
                    snapshot_billing(cursor, "local", source)
                self.assertEqual(stale.exception.status_code, 409)
                self.assertEqual(saved["billing_day"]["coverage_check"]["missing_job"], 1)

                # Late activity invalidates any assumption of the same set of attempts.
                self.write_attempt("2", 0, "fixture")
                fresh = check(manifest, save=False, status=0)
                self.assertNotEqual(fresh["ledger_revision"], first["ledger_revision"])
                self.assertEqual(billing_revision(cursor, *key)["coverage_status"], "unverified")
                self.assertEqual(billing_revision(cursor, *key, run_id, int(day["comparison_id"]))["coverage_status"],
                                 "matched")
                self.db.execute("REVOKE SELECT ON ledger_coverage_checks FROM lws_console_fixture")
                self.assertEqual(billing_revision(cursor, *key)["coverage_status"], "unavailable")

    def test_spend_drivers_and_scoped_experiment(self):
        from psycopg.rows import dict_row
        from lws.console.investigation import Windows, compare_spend
        from lws.console.insights import build_insights

        # Exercise the real aggregate SQL against isolated, fixed-size cohorts.
        with self.db.cursor(row_factory=dict_row) as cursor:
            cursor.execute("""
                CREATE TEMP TABLE accounting_requests AS
                SELECT 'local' AS project_id, d AS start_day_utc, 'openai' AS provider,
                       'summary' AS feature, 'user' AS customer, 'model-a' AS served_model,
                       'default' AS service_tier, '{}'::jsonb AS usage,
                       jsonb_build_object('long_context',false,'charges',jsonb_build_array(
                           jsonb_build_object('component','input','tokens',10000,'cost_pico_usd',p))) AS original_evidence,
                       p AS cost_pico_usd,p AS original_pico_usd
                FROM (VALUES (DATE '2026-11-18',10000000000),(DATE '2026-11-19',15000000000)) v(d,p)
                CROSS JOIN generate_series(1,10000)
            """)
            def comparison():
                return compare_spend(cursor, "local", Windows(SECOND, SECOND, FIRST, FIRST), "all", "feature", {})

            report = comparison()
            self.assertEqual(report["total"]["previous"]["cost"], str(100 * 10**12))
            self.assertEqual(report["total"]["current"]["cost"], str(150 * 10**12))
            delta = str(50 * 10**12)
            self.assertEqual(report["drivers_pico_usd"]["unit_prices"], delta)
            self.assertEqual(report["drivers_pico_usd"]["usage"], "0")
            cursor.execute("""
                UPDATE accounting_requests SET original_evidence =
                    jsonb_set(original_evidence,'{charges,0,tokens}','15000') WHERE start_day_utc=%s
            """, (SECOND,))
            effects = comparison()["drivers_pico_usd"]
            self.assertEqual((effects["unit_prices"], effects["usage"]), ("0", delta))
            cursor.execute("""
                UPDATE accounting_requests SET original_pico_usd=10000000000,
                    original_evidence=(SELECT original_evidence FROM accounting_requests WHERE start_day_utc=%s LIMIT 1)
                WHERE start_day_utc=%s
            """, (FIRST, SECOND))
            self.assertEqual(comparison()["drivers_pico_usd"]["historical_corrections"], delta)
            cursor.execute("UPDATE accounting_requests SET usage=NULL WHERE ctid=(SELECT ctid FROM accounting_requests LIMIT 1)")
            self.assertIsNone(comparison()["drivers_pico_usd"])

        evidence = dict(provider="openai", feature="q&a", model="model-a", calls=10000, inputs=100_000_000,
                        outputs=100_000, cached=1000, amount_usd=100, complete=True)
        def tips(**changes):
            return build_insights({"feature_models": [evidence | changes], "health": {"priced_usd": 100}})
        self.assertIn("inspect_cache", [card["id"] for card in tips()])
        self.assertIn("feature=q%26a&model=model-a", next(card["href"] for card in tips() if card["id"] == "inspect_cache"))
        self.assertNotIn("inspect_cache", [card["id"] for card in tips(complete=False)])
        self.assertNotIn("inspect_cache", [card["id"] for card in tips(feature="unattributed")])
        self.assertNotIn("inspect_cache", [card["id"] for card in tips(cached=10_000_000)])
        product = build_insights({
            "health": {"priced_usd": 100, "priced": 10, "unattributed_customer_usd": 20},
            "api_paths": [{"endpoint": "/v1/chat/completions", "model": "gpt-4o", "modality": "text_generation",
                           "requests": 8, "priced": 8, "amount_usd": 80, "avg_usd_per_priced_call": 10}],
            "use_case_mix": [{"label": "text_generation", "amount_usd": 80}],
            "model_use_cases": [{"modality": "text_generation", "model": "gpt-4o", "amount_usd": 80}],
            "top_models": [{"label": "gpt-4o", "amount_usd": 80}],
            "feature_models": [{"feature": "Support", "provider": "openai", "model": "gpt-4o",
                                "calls": 8, "amount_usd": 80}],
        })
        self.assertEqual([card["id"] for card in product[:3]],
                         ["tag_customers", "costliest_api_path", "use_case_text_generation"])

    def seed_correction(self):
        fixture = json.loads((ROOT / "testdata/replay/day.json").read_text())
        events = []
        for index, saved in enumerate(fixture["attempts"], 1):
            event = example_event(str(index)*32)
            event.pop("reservation")
            event.update(started_at=f"{FIRST}T12:00:00Z",finished_at=f"{FIRST}T12:00:01Z",
                         price_version=fixture["price_version"],price_sha256=fixture["price_sha256"],
                         requested_model=saved["served_model"],served_model=saved["served_model"],
                         usage=saved["usage"],cost_pico_usd=saved["cost_pico_usd"])
            event["tags"].update(customer=saved.get("customer","unattributed"),feature="summary")
            events.append((str(index).encode(),{b"event":json.dumps(event).encode()}))
        self.assertEqual(persist_batch(self.db, ROOT / "testdata/replay", events), [])
        api = ProviderFixture(self,(200,{"id":OPENAI.scope_id}),(200,page([openai_bucket(FIRST,SECOND,1000)])))
        return run_import(self.db,OPENAI,KEY,DAYS,ledger=LedgerScope("default",FIRST),http=api.http)

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "install the admin extra")
    def test_correction_lifecycle_and_approval_boundaries(self):
        from lws.billing.corrections import process_next
        with self.console_environment(), patch.dict(os.environ, {
            "LWS_FINANCE_DATABASE_URL": make_conninfo(self.dsn, user="lws_finance"), "LWS_ISSUES_DATABASE_URL":self.dsn,
        }), console_server() as address:
            self.db.execute("""
                INSERT INTO console_memberships VALUES ('local-workspace','reviewer','admin'),
                    ('local-workspace','observer','viewer');
                INSERT INTO console_project_access VALUES ('local-workspace','observer','local');
                GRANT SELECT ON requests,spend_issues,issue_evidence,issue_events TO lws_console_fixture;
            """)
            self.db.execute("CREATE ROLE lws_finance LOGIN")
            self.db.execute((ROOT / "db/grants/finance.sql").read_text())
            finance = self.enterContext(connect(os.environ["LWS_FINANCE_DATABASE_URL"]))
            for table in ("requests", "reservations", "ledger_members", "finance_events"):
                self.assertFalse(finance.execute("SELECT has_table_privilege(%s, 'UPDATE,DELETE')", (table,)).fetchone()[0])
            run = self.seed_correction()
            target = {"workspace":"local-workspace","project":"local"}
            params = urlencode(target)

            def call(path, body=None, *, actor="fixture-user", expected=200, operation=None):
                connection = http.client.HTTPConnection(*address,timeout=6)
                try:
                    headers = PROXY_HEADERS | {"x-lws-subject":actor,"content-type":"application/json",
                              "x-lws-finance":"1","Idempotency-Key":operation or str(uuid4())}
                    connection.request("POST" if body else "GET","/api/" + path,
                                       json.dumps(body) if body else None,headers=headers)
                    reply = connection.getresponse()
                    raw = reply.read()
                    self.assertEqual(reply.status, expected, (path,raw[:220]))
                    return json.loads(raw)
                finally:
                    connection.close()

            issue = call("issues?"+params,{"title":"Disputed historical input price","source":{
                "kind":"billing_gap","finding":"price","provider":"openai","scope_id":OPENAI.scope_id,
                "run_id":run,"day":str(FIRST)}},expected=201)["id"]
            policy = "workspaces/local-workspace/approval-policy"
            proposal = target | {"issue_id":issue,"start":str(FIRST),"end":str(FIRST),"model":"fixture-eligible",
                                "tier":"default","component":"input","rate":"4400","reason":"Price effective on service day",
                                "source":"local-contract-v2"}

            def inspect(identifier):
                return call(f"corrections/{identifier}?"+params)

            def calculate(body=proposal):
                identifier = call("corrections",body)["id"]
                self.assertTrue(process_next(finance))
                report = inspect(identifier)
                self.assertEqual(report["draft"]["status"],"ready")
                return report

            def act(report, action, reason="", **kwargs):
                draft = report["draft"]
                return call(f'corrections/{draft["id"]}/actions', target | {
                    "version":draft["version"],"digest":draft["preview_digest"],"action":action,"reason":reason
                },**kwargs)

            def primary():
                query = urlencode(target | {"provider":"openai","scope_id":OPENAI.scope_id,"day":str(FIRST)})
                return call("billing/revisions?"+query)["selected_revision"]

            call("corrections",proposal,actor="observer",expected=403)
            call("corrections",proposal | {"workspace":"foreign"},expected=403)
            failed = call("corrections", proposal)["id"]
            with patch.dict(os.environ, {"LWS_REPLAY_BIN": str(self.directory / "unavailable-binary")}):
                self.assertTrue(process_next(finance))
            self.assertEqual(inspect(failed)["draft"]["status"], "failed")
            self.assertFalse(process_next(finance))
            first, second = calculate(), calculate()
            altered = first | {"draft": first["draft"] | {"preview_digest": "0" * 64}}
            act(altered, "publish", expected=409)
            self.assertEqual(Decimal(primary()["ledger_usd"]),950)
            self.assertEqual(Decimal(first["days"][0]["proposed_usd"]),990)
            self.assertEqual(Decimal(first["days"][0]["proposed_unattributed_usd"]),100)
            self.assertEqual(first["attempts"][0]["after_evidence"]["charges"][0]["component"],"input")
            key = str(uuid4())
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _:act(first,"publish",operation=key),range(2)))
            self.assertEqual(results[0],results[1])
            self.assertEqual(Decimal(primary()["ledger_usd"]),990)
            self.assertEqual(Decimal(primary()["gap_ratio"]),Decimal("0.01"))
            self.assertEqual(self.db.execute("SELECT sum(cost_pico_usd) FROM requests").fetchone()[0],950*10**12)
            self.assertEqual(self.db.execute("SELECT sum(cost_pico_usd) FROM accounting_requests").fetchone()[0],990*10**12)
            self.assertEqual(inspect(second["draft"]["id"])["draft"]["status"],"stale")
            act(second,"publish",expected=409)
            published = inspect(first["draft"]["id"])
            from psycopg.rows import dict_row
            from lws.billing.corrections import preview_hash
            with finance.transaction(), finance.cursor(row_factory=dict_row) as cursor:
                self.assertEqual(preview_hash(cursor, published["draft"]), first["draft"]["preview_digest"])
            from .cost_files import confirm_cost_file, parse_cost_file
            from lws.console.console_data import billing_revision
            # Change the primary source in an isolated transaction, then discard the drill.
            with self.db.transaction(force_rollback=True), self.db.cursor(row_factory=dict_row) as cursor:
                report = parse_cost_file((ROOT / "testdata/billing/openai.csv").read_bytes(),
                                         OPENAI, midnight(THIRD + timedelta(days=1)))
                with self.db.cursor() as writer:
                    confirm_cost_file(writer, "local", "fixture-user", report)
                key = ("local", "openai", OPENAI.scope_id, FIRST)
                api = billing_revision(cursor, *key)
                self.assertEqual((api["amount_usd"], api["ledger_usd"], api["source_difference_usd"]),
                                 (1000, 990, 40))
                cursor.execute("""
                    INSERT INTO billing_source_selections
                        (project_id,provider,scope_id,effective_from,source,selected_by,previous_id)
                    VALUES (%s,%s,%s,%s,'csv','fixture-user',0)
                """, key)
                csv = billing_revision(cursor, *key)
                self.assertEqual((csv["amount_usd"], csv["ledger_usd"], csv["difference_usd"]), (1040, 990, 50))
                self.assertEqual(csv["comparison_status"], "over_threshold")
            before_policy = calculate(proposal | {"rate": "4500"})
            call(policy,target | {"action":"enable","version":1})
            act(before_policy, "publish", expected=409)
            self.assertTrue(inspect(before_policy["draft"]["id"])["draft"]["independent"])
            reverse_id = act(published,"reverse","Reinstate original contract")["id"]
            self.assertTrue(process_next(finance))
            reverse = inspect(reverse_id)
            act(reverse,"publish",expected=403)
            act(reverse,"submit")
            pending = inspect(reverse_id)
            act(pending,"approve",expected=403)
            call(policy,target | {"action":"request_disable","version":2})
            call(policy,target | {"action":"approve_disable","version":3},expected=403)
            call(policy,target | {"action":"approve_disable","version":3},actor="reviewer")
            self.assertTrue(inspect(reverse_id)["draft"]["independent"])
            act(pending,"publish",expected=403)
            self.db.execute("UPDATE console_memberships SET role='viewer' WHERE subject='reviewer'")
            act(pending,"approve",actor="reviewer",expected=403)
            self.db.execute("UPDATE console_memberships SET role='admin' WHERE subject='reviewer'")
            act(pending,"approve",actor="reviewer")
            self.assertEqual(Decimal(primary()["ledger_usd"]),950)
            self.assertEqual(self.db.execute("""
                SELECT array_agg(ledger_usd ORDER BY id) FROM ledger_comparisons WHERE day_utc=%s
            """,(FIRST,)).fetchone()[0], [950,990,950])
            self.assertEqual(self.db.execute("SELECT count(*) FROM reservations").fetchone()[0],0)
            rejected = calculate()
            act(rejected,"reject",expected=422)
            act(rejected,"reject","Insufficient documentation",actor="reviewer")
            self.assertEqual(inspect(rejected["draft"]["id"])["draft"]["status"],"rejected")

            # Two full batches and a partial final batch. A preview cannot change a report.
            events = []
            fixture = json.loads((ROOT / "testdata/replay/day.json").read_text())
            for i in range(400):
                event = example_event(f"{i:032x}")
                event.pop("reservation")
                event.update(started_at=f"{FIRST}T13:00:00Z", finished_at=f"{FIRST}T13:00:01Z",
                             price_version=fixture["price_version"], price_sha256=fixture["price_sha256"],
                             requested_model="fixture-eligible", served_model="fixture-eligible",
                             usage={"input_tokens": 100, "output_tokens": 0}, cost_pico_usd=400_000_000_000)
                events.append((str(i).encode(), {b"event": json.dumps(event).encode()}))
            from .ledger import refresh_day
            # Roll back the independent rehearsal so the backup contains the original three revisions.
            with self.db.transaction(force_rollback=True):
                self.assertFalse(persist_batch(self.db, ROOT / "testdata/replay", events))
                with self.db.cursor() as writer:
                    refresh_day(writer, ("local", "openai", OPENAI.scope_id, FIRST))
                with self.db.cursor(row_factory=dict_row) as cursor:
                    from lws.console.corrections import Proposal, create
                    identifier = create(cursor, Proposal(**proposal), "fixture-user", {"independent": True},
                                        {"provider": "openai", "scope_id": OPENAI.scope_id})
                self.assertTrue(process_next(self.db))
                self.assertEqual(self.db.execute("""
                    SELECT count(*), sum(after_pico-before_pico) FROM correction_changes
                    WHERE correction_id=%s AND outcome='changed'
                """, (identifier,)).fetchone(), (401, 56*10**12))
                self.assertEqual(self.db.execute("SELECT sum(cost_pico_usd) FROM accounting_requests").fetchone()[0],
                                 1110*10**12)
            archive = self.directory / "corrections.dump"
            subprocess.run(["pg_dump", "--format=custom", "--file", archive, "--dbname", self.dsn],
                           check=True, capture_output=True)
            self.db.execute("CREATE DATABASE recovered")
            restored_url = make_conninfo(self.dsn, dbname="recovered")
            subprocess.run(["pg_restore", "--exit-on-error", "--no-owner", "--no-privileges",
                            "--dbname", restored_url, archive], check=True, capture_output=True)
            with connect(restored_url) as restored:
                self.assertEqual(restored.execute("SELECT ledger_usd FROM ledger_comparisons WHERE day_utc=%s ORDER BY id", (FIRST,)).fetchall(),
                                 [(950,), (990,), (950,)])
                self.assertEqual(restored.execute("SELECT sum(cost_pico_usd) FROM accounting_requests").fetchone()[0],
                                 950 * 10**12)
                self.assertEqual(restored.execute("SELECT independent,version FROM correction_policy").fetchone(),
                                 (False, 4))
                for table in ("provider_daily_cost_revisions", "finance_events", "issue_events", "issue_evidence",
                              "correction_changes", "price_versions", "ledger_members"):
                    query = f"SELECT to_jsonb(t) FROM {table} t ORDER BY to_jsonb(t)"
                    expected = self.db.execute(query).fetchall()
                    self.assertTrue(expected)
                    self.assertEqual(restored.execute(query).fetchall(), expected)

    def test_backfills_available_legacy_totals_and_comparisons(self):
        self.db.execute("CREATE DATABASE legacy")
        legacy = self.enterContext(connect(make_conninfo(self.dsn, dbname="legacy")))
        for migration in sorted((ROOT / "db" / "migrations").glob("*.sql")):
            if migration.name >= "007_":
                break
            legacy.execute(migration.read_text())
        fetched = midnight(THIRD)
        run_id = legacy.execute("""
            INSERT INTO reconciliation_runs (provider, scope_id, start_day_utc, end_day_utc, finished_at, status)
            VALUES ('openai', %s, %s, %s, %s, 'succeeded') RETURNING id
        """, (OPENAI.scope_id, FIRST, SECOND, fetched)).fetchone()[0]
        legacy.execute("""
            INSERT INTO provider_daily_costs (provider, scope_id, day_utc, run_id, fetched_at, currency, cost_basis, amount_usd)
            VALUES ('openai', %s, %s, %s, %s, 'USD', 'project_cost', 100)
        """, (OPENAI.scope_id, FIRST, run_id, fetched))
        legacy.execute("""
            INSERT INTO daily_ledger_comparisons (provider, scope_id, day_utc, run_id, status,
                ledger_usd, difference_usd, gap_ratio, attempts_by_cost_status, cross_midnight_attempts)
            VALUES ('openai', %s, %s, %s, 'within_threshold', 98, 2, 0.02, '{"priced":1}', 1)
        """, (OPENAI.scope_id, FIRST, run_id))
        migrate(legacy)
        migrate(legacy)
        self.assertEqual(legacy.execute("SELECT run_id, amount_usd, provider_requests FROM provider_daily_cost_revisions").fetchall(),
                         [(run_id, Decimal(100), None)])
        self.assertEqual(legacy.execute("SELECT run_id, difference_usd, ledger_unattributed_usd FROM daily_ledger_comparison_revisions").fetchall(),
                         [(run_id, Decimal(2), None)])

    def test_backup_restores_ledger_billing_and_issue_evidence(self):
        from io import StringIO
        from psycopg.rows import dict_row
        from lws.console.console_data import billing_revision
        from .coverage import record_coverage, verify_manifest
        from .ledger import refresh_day

        for program in ("pg_dump", "pg_restore"):
            if not shutil.which(program):
                self.skipTest(f"{program} is required")
        self.write_attempt("1", 98_000_000_000_000, "fixture")
        with self.console_environment():
            fixture = ProviderFixture(self, (200, {"id": OPENAI.scope_id}), (200, page([openai_bucket(FIRST, SECOND, 100)])))
            run = run_import(self.db, OPENAI, KEY, DAYS, ledger=LedgerScope("fixture", FIRST), http=fixture.http)
        key = ("local", "openai", OPENAI.scope_id, FIRST)
        with self.db.transaction(), self.db.cursor() as cursor:
            revision = refresh_day(cursor, key)
            source = StringIO("kind,attempt_id\nweb," + "1" * 32 + "\njob," + "2" * 32 + "\n")
            check = record_coverage(cursor, revision, verify_manifest(cursor, revision, source))
        issue_id = uuid4()
        self.db.execute("""
            INSERT INTO spend_issues (id, workspace_id, project_id, title, created_by)
            VALUES (%s, 'local-workspace', 'local', 'Fixture issue', 'fixture-user')
        """, (issue_id,))
        snapshot = json.dumps({"billing_day": {"run_id": str(run), "amount_usd": "100",
                                              "coverage_check": {"id": str(check), "missing_job": 1}}})
        self.db.execute("""
            INSERT INTO issue_evidence (issue_id, kind, sha256, snapshot)
            VALUES (%s, 'billing_gap', %s, %s::jsonb)
        """, (issue_id, sha256(snapshot.encode()).hexdigest(), snapshot))
        self.db.execute("""
            INSERT INTO issue_events (workspace_id, project_id, issue_id, version, operation_id, operation_sha256, actor, kind, detail)
            VALUES ('local-workspace', 'local', %s, 1, %s, %s, 'fixture-user', 'created', '{}')
        """, (issue_id, uuid4(), "0" * 64))
        archive = self.directory / "lws.dump"
        subprocess.run(["pg_dump", "--format=custom", "--file", archive, "--dbname", self.dsn], check=True, capture_output=True)
        self.db.execute("CREATE DATABASE restored")
        restored_url = make_conninfo(self.dsn, dbname="restored")
        subprocess.run(["pg_restore", "--exit-on-error", "--no-owner", "--no-privileges", "--dbname", restored_url, archive],
                       check=True, capture_output=True)
        with connect(restored_url) as restored:
            with restored.cursor(row_factory=dict_row) as reader:
                report = billing_revision(reader, *key)
                self.assertEqual(report["coverage_status"], "mismatch")
                self.assertEqual(report["coverage_check"]["id"], str(check))
                self.assertEqual(report["coverage_check"]["missing_job"], 1)
            self.assertEqual(restored.execute("SELECT sum(cost_pico_usd) FROM requests").fetchone()[0], 98_000_000_000_000)
            self.assertEqual(restored.execute("SELECT count(*) FROM price_versions").fetchone()[0], 1)
            self.assertEqual(restored.execute("SELECT ledger_usd FROM daily_ledger_comparison_revisions WHERE run_id = %s AND day_utc = %s",
                                              (run, FIRST)).fetchone()[0], Decimal(98))
            self.assertEqual(restored.execute("SELECT snapshot FROM issue_evidence WHERE issue_id = %s", (issue_id,)).fetchone()[0],
                             json.loads(snapshot))
            self.assertEqual(restored.execute("SELECT actor, version FROM issue_events WHERE issue_id = %s", (issue_id,)).fetchall(),
                             [("fixture-user", 1)])

    def test_scoped_ledger_comparison_uses_utc_day_and_updates_after_late_requests(self):
        self.write_attempt("1", 98_000_000_000_000, "fixture")
        self.write_attempt("2", 900_000_000_000_000, "different-account")
        mapping = LedgerScope("fixture", FIRST)
        fixture = ProviderFixture(
            self, (200, {"id": OPENAI.scope_id}),
            (200, page([openai_bucket(FIRST, SECOND, 100), openai_bucket(SECOND, THIRD, 100)])),
        )
        run_import(self.db, OPENAI, KEY, DAYS, ledger=mapping, http=fixture.http)
        row = self.db.execute(
            "SELECT status, ledger_usd, gap_ratio, cross_midnight_attempts "
            "FROM daily_ledger_comparisons WHERE day_utc = %s", (FIRST,),
        ).fetchone()
        self.assertEqual(row, ("within_threshold", Decimal("98"), Decimal("0.02"), 1))

        self.write_attempt("3", None, "fixture")
        self.write_attempt("4", 5_000_000_000_000, "fixture")
        revised = ProviderFixture(
            self, (200, {"id": OPENAI.scope_id}), (200, page([openai_bucket(FIRST, SECOND, 100)])),
        )
        run_import(self.db, OPENAI, KEY, DAYS, ledger=mapping, http=revised.http)
        row = self.db.execute(
            "SELECT status, ledger_usd, difference_usd, attempts_by_cost_status "
            "FROM daily_ledger_comparisons WHERE day_utc = %s", (FIRST,),
        ).fetchone()
        self.assertEqual(row, ("over_threshold", Decimal("103"), Decimal("-3"), {"priced": 2, "missing_usage": 1}))

        other = BillingScope("openai", "proj_other")
        conflict = ProviderFixture(
            self, (200, {"id": other.scope_id}),
            (200, page([openai_bucket(FIRST, SECOND, 100, other.scope_id)])),
        )
        with self.assertRaisesRegex(ImportErrorCode, "^ledger_mapping_conflict$"):
            run_import(self.db, other, KEY, DAYS, ledger=mapping, http=conflict.http)
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM provider_daily_costs WHERE scope_id = %s", (other.scope_id,),
        ).fetchone()[0], 0)

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "install the admin extra")
    def test_dashboard_reads_provider_only_flags_provisional_and_failed_refresh(self):
        from lws.console.dashboard import dashboard, live, ready

        billed = [openai_bucket(FIRST, SECOND, 100), openai_bucket(SECOND, THIRD, 100)]
        fixture = ProviderFixture(self, (200, {"id": OPENAI.scope_id}), (200, page(billed)))
        run_import(self.db, OPENAI, KEY, DAYS, http=fixture.http)
        with self.console_environment(), patch("lws.console.dashboard.datetime") as clock:
            clock.now.return_value = midnight(THIRD)
            self.assertEqual(live().status_code, 204)
            self.assertEqual(ready().status_code, 204)
            with patch.dict(os.environ, {"LWS_DASHBOARD_DATABASE_URL": self.dsn + " dbname=missing_readiness_database"}):
                self.assertEqual(live().status_code, 204)
                self.assertEqual(ready().status_code, 503)
            response = dashboard(signed_in_request(), workspace="", project="")
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"Provider only", response.body)
            self.assertNotIn(b"Gap over 2%", response.body)

            self.write_attempt("1", 96_000_000_000_000, "fixture")
            self.write_attempt("9", 5_000_000_000_000, "fixture", project="unmapped")
            fixture = ProviderFixture(self, (200, {"id": OPENAI.scope_id}), (200, page(billed)))
            run_import(self.db, OPENAI, KEY, DAYS, ledger=LedgerScope("fixture", FIRST), http=fixture.http)
            self.write_attempt("2", 96_000_000_000_000, "fixture", provider="anthropic")
            fixture = ProviderFixture(
                self, (200, {"id": ANTHROPIC.scope_id}),
                (200, page([anthropic_row(FIRST, SECOND, "10000.000001", "12000")],
                           data_refreshed_at=f"{FIRST}T23:00:00Z")),
            )
            run_import(self.db, ANTHROPIC, KEY, DAYS, ledger=LedgerScope("fixture", FIRST), http=fixture.http)
            failed = ProviderFixture(self, (200, {"id": OPENAI.scope_id}), (500, {"private": KEY}))
            with self.assertRaisesRegex(ImportErrorCode, "^provider_http_500$"):
                run_import(self.db, OPENAI, KEY, DAYS, http=failed.http)
            with console_server() as address:
                connection = http.client.HTTPConnection(*address, timeout=5)
                try:
                    connection.request("GET", "/report", headers=PROXY_HEADERS)
                    response = connection.getresponse()
                    body = response.read()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.getheader("Cache-Control"), "no-store")
                    self.assertIn(b"Gap over 2%", body)
                    self.assertIn(b"$96.00", body)
                    self.assertIn(b"$100.00000001", body)
                    self.assertIn(b"Provisional", body)
                    self.assertIn(b"Refresh failed. Showing last saved result.", body)
                    self.assertNotIn(KEY.encode(), body)
                    self.assertNotIn(b"ignored@example.test", body)
                    connection.request("GET", "/", headers={"Host": "outside.example.test"})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 400)
                    response.read()
                    for path, heading in (
                        ("/", b"Your LWS workspace"),
                        ("/product", b"See who"),
                        ("/providers", b"Google Gemini"),
                        ("/security", b"<title>Security"),
                        ("/docs", b"<title>Docs"),
                        ("/changelog", b"Daily provider reconciliation"),
                    ):
                        connection.request("GET", path)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200, path)
                        self.assertIn(heading, response.read())
                    connection.request("GET", "/?demo=1&view=spend")
                    response = connection.getresponse()
                    self.assertEqual(response.status, 307)
                    self.assertEqual(response.getheader("Location"), "/console?view=spend")
                    response.read()
                    for path, ancestors in (("/console", "none"), ("/preview", "self")):
                        connection.request("GET", path, headers=PROXY_HEADERS)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertIn(f"frame-ancestors '{ancestors}'", response.getheader("Content-Security-Policy"))
                        self.assertIn(b"Console data", response.read())
                    for path in ("/preview", "/api/console", "/api/investigation/export?demo=1",
                                 f"/api/billing/revisions?provider=openai&scope_id={OPENAI.scope_id}&day={FIRST}"):
                        connection.request("GET", path)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 401, path)
                        response.read()
                    connection.request("GET", "/preview?demo=1")
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertIn(b"Console data", response.read())
                    connection.request("GET", "/api/console?demo=1&view=finance")
                    response = connection.getresponse()
                    demo = json.loads(response.read())
                    self.assertEqual(response.status, 200)
                    self.assertEqual(demo["status"], "ok")
                    self.assertTrue(demo["demo"])
                    self.assertEqual(demo["scope"]["project_id"], "demo")
                finally:
                    connection.close()

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "install the admin extra")
    def test_console_reads_scoped_rows_and_respects_reporting_permissions(self):
        from lws.console.dashboard import ConsoleQuery, console_snapshot

        self.write_attempt("1", 6_000_000, "fixture", reservation=True)
        self.write_attempt("2", None, "fixture", provider="anthropic")
        self.write_attempt("3", None, "fixture", provider="groq")
        self.db.execute("UPDATE requests SET recorded_at = finished_at + interval '6 minutes' WHERE provider = 'openai'")
        self.db.execute("UPDATE requests SET recorded_at = NULL WHERE provider = 'anthropic'")
        fixture = ProviderFixture(
            self, (200, {"id": OPENAI.scope_id}), (200, page([openai_bucket(FIRST, SECOND, 0.125)])),
        )
        run_import(self.db, OPENAI, KEY, DAYS, http=fixture.http)
        def snapshot(view, **options):
            arguments = {"view": view, "provider": "openai"} | options
            response = console_snapshot(signed_in_request(), ConsoleQuery(**arguments))
            self.assertEqual(response.status_code, 200, response.body)
            return json.loads(response.body)

        with (
            self.console_environment(),
            patch("lws.console.dashboard.datetime") as clock,
        ):
            clock.now.return_value = midnight(THIRD)
            home = snapshot("overview")
            self.assertEqual(
                [row["amount_usd"] for row in home["reports"] if row["amount_usd"] is not None],
                ["0.125"],
            )
            self.assertFalse(home["permissions"]["ledger"])
            self.assertNotIn("ledger", home)
            finance = snapshot("finance")
            self.assertEqual(finance["reports"], home["reports"])
            self.assertNotIn("finance", finance)
            self.assertIn("close", finance)
            self.db.execute("GRANT SELECT ON requests, reservations TO lws_console_fixture")
            priced = snapshot("finance", provider="all")
            self.assertEqual(priced["finance"]["api_paths"][0]["endpoint"], "/v1/responses")
            self.assertEqual(priced["finance"]["model_use_cases"][0]["model"], "gpt-5.4-mini")
            self.assertIn("unattributed_customer_usd", priced["finance"]["health"])
            self.assertTrue(priced["prices"]["available"])
            recorded = snapshot("requests", q="req_fixture")["requests"][0]
            self.assertEqual(recorded["requested_model"], "gpt-5.4-mini")
            self.assertEqual(recorded["reservation"]["state"], "settled")
            spend = snapshot("spend", dimension="model")
            self.assertEqual(spend["groups"][0]["label"], "gpt-5.4-mini")
            self.assertEqual(Decimal(spend["groups"][0]["amount_usd"]), Decimal("0.000006"))
            ledger = spend["ledger"][0]
            self.assertEqual((ledger["requests"], ledger["timed_deliveries"], ledger["delayed_deliveries"]), (1, 1, 1))
            self.assertEqual(len(snapshot("requests", q="gpt-5.4")["requests"]), 1)
            recorded = snapshot("requests", q="req_fixture")["requests"][0]
            self.assertEqual(recorded["cost_pico_usd"], "6000000")
            self.assertEqual(recorded["price_sha256"], example_event()["price_sha256"])
            self.assertIsNone(recorded["cost_evidence"])
            self.assertEqual(snapshot("requests", q="%")["requests"], [])
            legacy = snapshot("requests", provider="anthropic")["requests"][0]
            self.assertIsNone(legacy["amount_usd"])
            self.assertIsNone(legacy["recorded_at"])
            compatible = snapshot("requests", provider="groq")
            self.assertIn("groq", compatible["providers"])
            self.assertEqual([row["provider"] for row in compatible["requests"]], ["groq"])
            self.assertEqual(snapshot("budgets")["budgets"][0]["soft_budgets"], ["local-budget"])
            self.assertEqual(snapshot("sources")["imports"][0]["scope_id"], OPENAI.scope_id)

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "install the admin extra")
    def test_investigation_paginates_exact_amounts_and_denies_cross_project_access(self):
        price_book = self.directory / "test-support.yaml"
        price_book.write_text("""version: test-support
effective_from: 2026-11-01T00:00:00Z
currency: USD
models:
  - provider: openai
    ids: [gpt-5.4-mini]
    tiers:
      default:
        rates: {input: '10'}
""")
        digest = sha256(price_book.read_bytes()).hexdigest()
        entries = []
        for days_ago, customer, dollars, count in (
            (9, "Acme", 180, 30), (9, "Orbit", 200, 40), (9, "unattributed", 100, 20),
            (2, "Acme", 430, 60), (2, "Orbit", 240, 40), (2, "unattributed", 110, 20),
            (2, "Acme", None, 1),
        ):
            day = midnight(THIRD - timedelta(days=days_ago))
            for index in range(count):
                attempt_id = sha256(f"{days_ago}:{customer}:{dollars}:{index}".encode()).hexdigest()[:32]
                event = example_event(attempt_id)
                event.pop("reservation")
                started = day + timedelta(hours=12, seconds=index)
                event.update(started_at=started.isoformat(), finished_at=(started + timedelta(seconds=1)).isoformat(),
                             price_version="test-support", price_sha256=digest)
                event["tags"].update(customer=customer, feature="Support", env="production", team="Platform")
                if dollars is None:
                    event.update(usage=None, cost_pico_usd=None, cost_status="missing_usage")
                else:
                    total_tokens = dollars * 100_000
                    tokens = (index + 1) * total_tokens // count - index * total_tokens // count
                    cost = tokens * 10_000_000
                    event.update(usage={"input_tokens": tokens, "output_tokens": 0}, cost_pico_usd=cost,
                                 cost_evidence={"long_context": False, "charges": [{
                                     "component": "input", "tokens": tokens,
                                     "rate_pico_usd_per_token": 10_000_000, "cost_pico_usd": cost,
                                 }]})
                entries.append((f"{len(entries) + 1}-0".encode(), {b"event": json.dumps(event).encode()}))
        self.assertEqual(persist_batch(self.db, self.directory, entries), [])
        self.write_attempt("a", 99_000_000_000_000, "fixture", project="foreign")
        self.write_attempt("b", 98_000_000_000_000, "fixture", project="other-local")

        with (self.console_environment(role="viewer"), patch("lws.console.dashboard.datetime") as clock):
            clock.now.return_value = midnight(THIRD)
            self.db.execute("""
                GRANT SELECT ON requests TO lws_console_fixture;
                INSERT INTO console_workspaces VALUES ('another-workspace', 'Private workspace');
                INSERT INTO console_projects VALUES ('foreign', 'another-workspace', 'Private project'),
                    ('other-local', 'local-workspace', 'Restricted project');
            """)
            with console_server() as address:
                connection = http.client.HTTPConnection(*address, timeout=5)
                self.addCleanup(connection.close)

                def get(path="/api/console", headers=PROXY_HEADERS, expected=200, **query):
                    connection.request("GET", path + "?" + urlencode(query), headers=headers)
                    response = connection.getresponse()
                    data = response.read()
                    self.assertEqual(response.status, expected, data)
                    return data

                get(headers={}, view="investigate", expected=401)
                get(headers=PROXY_HEADERS | {"x-lws-proxy-token": "wrong-token"}, expected=401)
                get(headers=PROXY_HEADERS | {"x-lws-subject": "unassigned"}, expected=403)
                get(view="investigate", workspace="another-workspace", project="foreign", expected=403)
                get(view="investigate", project="other-local", expected=403)
                get(view="investigate", current_end=THIRD, expected=422)
                get(view="investigate", current_end=SECOND, previous_end=SECOND, expected=422)
                get(view="requests", project="foreign", attempt="a" * 32, expected=403)
                get(view="requests", project="local", attempt="a" * 32, expected=404)
                get("/report", project="foreign", expected=403)
                get("/api/investigation/export", project="foreign", expected=403)
                get("/api/investigation/export", headers={}, expected=401)

                payload = json.loads(get(view="investigate", feature="Support", env="production"))
                self.assertEqual([item["project_id"] for item in payload["scope"]["projects"]], ["local"])
                comparison = payload["comparison"]
                self.assertIsNone(comparison["drivers_pico_usd"])
                filtered = json.loads(get(view="investigate", team="Platform", customer="Orbit"))["comparison"]
                self.assertEqual(filtered["drivers_pico_usd"]["usage"], str(40*10**12))
                self.assertEqual(json.loads(get(view="investigate", team="Other"))["comparison"]["groups"], [])
                payload = json.loads(get(view="finance", days=14))
                finance = payload["finance"]
                self.assertNotIn("inspect_cache", [card["id"] for card in finance["insights"]])
                self.assertTrue(finance["api_paths"])
                self.assertTrue(finance["model_use_cases"])
                self.assertIn("close", payload)
                self.assertIn("matched", payload["close"]["coverage"])
                prices = json.loads(get("/api/prices", days=14))
                self.assertTrue(prices["available"])
                self.assertTrue(any(row["calls"] for row in prices["versions"]))
                corrections = json.loads(get("/api/corrections", workspace="local-workspace", project="local"))
                self.assertTrue(corrections["available"])
                total = comparison["total"]
                acme, orbit, unattributed = comparison["groups"]
                self.assertEqual([row["label"] for row in (acme, orbit, unattributed)], ["Acme", "Orbit", "unattributed"])
                self.assertEqual((total["previous"]["cost"], total["current"]["cost"], total["delta"]),
                                 ("480000000000000", "780000000000000", "300000000000000"))
                self.assertEqual(total["current"]["unattributed"], "110000000000000")
                self.assertEqual((acme["delta"], acme["current"]["requests"], acme["current"]["priced"]),
                                 ("250000000000000", 61, 60))
                windows = comparison["windows"]
                filters = {"view": "requests", "workspace": "local-workspace", "project": "local", "customer": "Acme",
                           "feature": "Support", "env": "production", "start": windows["current_start"], "end": windows["current_end"]}
                first = json.loads(get(**filters))
                second = json.loads(get(after=first["next_page"], **filters))
                requests = first["requests"] + second["requests"]
                self.assertEqual((len(first["requests"]), len(second["requests"]), second["next_page"]), (50, 11, None))
                self.assertEqual(first["request_totals"], {"requests": 61, "priced": 60, "cost": "430000000000000", "unattributed": "0"})
                legacy = json.loads(get(demo=1, **filters))
                self.assertEqual(legacy["request_totals"], first["request_totals"])
                self.assertEqual(legacy["requests"], first["requests"])
                self.assertEqual(second["request_totals"], first["request_totals"])
                self.assertEqual(len({row["attempt_id"] for row in requests}), 61)
                self.assertEqual(sum(int(row["cost_pico_usd"] or 0) for row in requests), int(acme["current"]["cost"]))
                priced = next(row for row in requests if row["cost_evidence"])
                self.assertEqual(priced["price_sha256"], digest)
                detail = json.loads(get(attempt=priced["attempt_id"], **filters))
                self.assertEqual(detail["requests"], [priced])
                csv = get("/api/investigation/export", project="local", customer="Acme", env="production").decode()
                self.assertIn("430000000000000", csv)
                self.assertNotIn("Private", csv)
                self.assertNotIn("99000000000000", csv)

    def console_environment(self, *, role="admin"):
        self.db.execute("CREATE ROLE lws_console_fixture LOGIN")
        self.db.execute("""
            GRANT SELECT ON console_workspaces, console_projects, console_memberships, console_project_access,
                console_billing_scopes, provider_daily_costs, reconciliation_runs, provider_daily_cost_revisions,
                daily_ledger_comparison_revisions, billing_source_selections, billing_csv_heads, reporting_feed_health,
                ledger_comparisons,ledger_revisions,ledger_coverage_checks,accounting_requests,
                price_versions,corrections TO lws_console_fixture;
            INSERT INTO console_workspaces VALUES ('local-workspace', 'Fixture workspace');
            INSERT INTO console_projects VALUES ('local', 'local-workspace', 'Fixture project');
        """)
        self.db.execute("INSERT INTO console_memberships VALUES ('local-workspace', 'fixture-user', %s)", (role,))
        self.db.execute("INSERT INTO console_project_access VALUES ('local-workspace', 'fixture-user', 'local')")
        self.db.execute("INSERT INTO console_billing_scopes VALUES ('openai', %s, 'local'), ('anthropic', %s, 'local')",
                        (OPENAI.scope_id, ANTHROPIC.scope_id))
        return patch.dict(os.environ, {"LWS_DASHBOARD_DATABASE_URL": f"{self.dsn} user=lws_console_fixture",
                                       "LWS_DASHBOARD_PROXY_TOKEN": PROXY_TOKEN})

    @unittest.skipUnless(importlib.util.find_spec("fastapi"), "install the admin extra")
    def test_issue_workflow_preserves_evidence_and_serializes_retries(self):
        reader = "lws_console_fixture"
        writer = "lws_issue_fixture"
        self.write_attempt("1", 96_000_000_000_000, "billing")
        self.write_attempt("2", 6_000_000, "other")
        with (self.console_environment(role="investigator"),
              patch.dict(os.environ, {"LWS_ISSUES_DATABASE_URL": f"{self.dsn} user={writer}"}),
              patch("lws.console.dashboard.datetime") as dashboard_clock,
              patch("lws.console.spend_issues.datetime") as issue_clock):
            dashboard_clock.now.return_value = issue_clock.now.return_value = midnight(THIRD)
            self.db.execute("""
                CREATE ROLE lws_issue_fixture LOGIN;
                GRANT SELECT ON console_workspaces, console_projects, console_memberships, console_project_access TO lws_issue_fixture;
                GRANT SELECT, INSERT ON spend_issues, issue_events TO lws_issue_fixture;
                GRANT UPDATE (owner_subject, status, resolved_at, updated_at, version) ON spend_issues TO lws_issue_fixture;
                GRANT INSERT ON issue_evidence, issue_exports TO lws_issue_fixture;
                GRANT SELECT ON requests, spend_issues, issue_evidence, issue_events TO lws_console_fixture;
                INSERT INTO console_workspaces VALUES ('foreign-workspace', 'Foreign workspace');
                INSERT INTO console_projects VALUES ('foreign', 'foreign-workspace', 'Foreign project'),
                    ('other-local', 'local-workspace', 'Other project');
                INSERT INTO console_memberships VALUES ('local-workspace', 'reviewer', 'viewer'),
                    ('local-workspace', 'project-owner', 'investigator'), ('local-workspace', 'outsider', 'investigator');
                INSERT INTO console_project_access VALUES ('local-workspace', 'reviewer', 'local'),
                    ('local-workspace', 'project-owner', 'local'), ('local-workspace', 'outsider', 'other-local'),
                    ('local-workspace', 'fixture-user', 'other-local');
            """)
            self.assertEqual(self.db.execute("""
                SELECT has_table_privilege(%s, 'requests', 'SELECT'), has_table_privilege(%s, 'issue_evidence', 'UPDATE'),
                       has_table_privilege(%s, 'issue_events', 'DELETE'), has_table_privilege(%s, 'issue_events', 'INSERT')
            """, (writer, writer, writer, reader)).fetchone(), (False, False, False, False))

            def import_cost(amount):
                fixture = ProviderFixture(self, (200, {"id": OPENAI.scope_id}), (200, page([openai_bucket(FIRST, SECOND, amount)])))
                return run_import(self.db, OPENAI, KEY, DAYS, ledger=LedgerScope("billing", FIRST), http=fixture.http)

            run = import_cost(100)
            with console_server() as address:
                def call(path="/api/issues", *, body=None, key=None, actor="fixture-user", status=200,
                         project="local", workspace="local-workspace", inbox_status=None, **filters):
                    if inbox_status:
                        filters["status"] = inbox_status
                    query = urlencode({"workspace": workspace, "project": project, **filters})
                    headers = PROXY_HEADERS | {"x-lws-subject": actor}
                    if body is not None:
                        headers.update({"Content-Type": "application/json", "Idempotency-Key": key or str(uuid4())})
                    connection = http.client.HTTPConnection(*address, timeout=7)
                    try:
                        connection.request("POST" if body is not None else "GET", f"{path}?{query}",
                                           body=json.dumps(body) if body is not None else None, headers=headers)
                        response = connection.getresponse()
                        raw = response.read()
                        if status is not None:
                            self.assertEqual(response.status, status, raw)
                        return response.status, json.loads(raw), response.getheader("Content-Disposition")
                    finally:
                        connection.close()

                windows = {"window_days": 7, "current_end": str(FIRST), "previous_end": str(FIRST - timedelta(days=7))}
                comparison = call("/api/console", view="investigate", **windows)[1]["comparison"]
                spend_body = {"title": "Investigate Support spend", "source": {
                    "kind": "spend_comparison", "fingerprint": comparison["fingerprint"], **windows}}
                billing_body = {"title": "Investigate provider gap", "source": {
                    "kind": "billing_gap", "provider": OPENAI.provider, "scope_id": OPENAI.scope_id,
                    "day": str(FIRST), "run_id": run}}
                call(body=spend_body, actor="reviewer", status=403)
                spend_key = str(uuid4())
                spend_id = call(body=spend_body, key=spend_key, status=201)[1]["id"]
                bill_id = call(body=billing_body, status=201)[1]["id"]
                self.assertEqual(len(call()[1]["issues"]), 2)
                spend_link, bill_link = (f"/api/issues/{value}" for value in (spend_id, bill_id))
                spend_before = call(spend_link)[1]["evidence"]
                report_before = call(bill_link)[1]["evidence"]
                self.assertEqual(spend_before["snapshot"]["selected_totals"]["current"]["cost"], "96000006000000")
                self.assertEqual(report_before["snapshot"]["billing_day"]["run_id"], str(run))
                self.assertEqual(report_before["snapshot"]["billing_day"]["difference_usd"], "4.000000000000")
                saved_rows = spend_before["snapshot"]["request_samples"]["current"]["requests"]
                self.assertEqual({row["price_sha256"] for row in saved_rows}, {example_event()["price_sha256"]})

                self.write_attempt("3", 1_000_000_000_000, "billing")
                import_cost(116)
                call(body=spend_body, status=409)
                call(body=billing_body, status=409)
                pinned = billing_body | {"source": billing_body["source"] | {"pinned": True}}
                pin_id = call(body=pinned, status=201)[1]["id"]
                old_bill = call(f"/api/issues/{pin_id}")[1]["evidence"]["snapshot"]["billing_day"]
                self.assertEqual((old_bill["run_id"], old_bill["amount_usd"], old_bill["is_current"]), (str(run), "100", False))
                replay = call(body=spend_body, key=spend_key, status=201)[1]
                self.assertEqual(replay, {"id": spend_id, "version": 1})
                call(body=spend_body | {"title": "Different operation"}, key=spend_key, status=409)
                self.assertEqual(call(spend_link)[1]["evidence"], spend_before)
                self.assertEqual(call(bill_link)[1]["evidence"], report_before)

                actions = spend_link + "/actions"
                assignment = {"action": "assign", "owner": "project-owner", "expected_version": 1}
                call(actions, body=assignment, actor="reviewer", status=403)
                call(actions, body=assignment | {"owner": "outsider"}, status=422)
                call(actions, body=assignment, project="other-local", status=404)
                call(spend_link, project="other-local", status=404)
                call(spend_link + "/export", project="other-local", status=404)
                call(spend_link, workspace="foreign-workspace", project="foreign", status=403)
                call(actions, body=assignment, workspace="foreign-workspace", project="foreign", status=403)
                call(spend_link + "/export", workspace="foreign-workspace", project="foreign", status=403)
                assigned_key = str(uuid4())
                assigned = call(actions, body=assignment, key=assigned_key)[1]
                self.assertEqual(call(actions, body=assignment, key=assigned_key)[1], assigned)
                call(actions, body={"action": "note", "note": "Confirmed which requests drove the increase.", "expected_version": 2})

                barrier = threading.Barrier(2)

                def resolve(note):
                    key = str(uuid4())
                    action = {"action": "resolve", "note": note, "expected_version": 3}
                    barrier.wait(timeout=5)
                    code = call(actions, body=action, key=key, actor="project-owner", status=None)[0]
                    return code, key, action

                with ThreadPoolExecutor(max_workers=2) as pool:
                    outcomes = list(pool.map(resolve, ("Corrected customer attribution.", "Reviewed with Finance.")))
                self.assertEqual(sorted(code for code, _, _ in outcomes), [200, 409])
                _, winner_key, winner = next(item for item in outcomes if item[0] == 200)
                self.assertEqual(call(actions, body=winner, key=winner_key, actor="project-owner")[1]["version"], 4)
                self.assertEqual([row["id"] for row in call(inbox_status="resolved")[1]["issues"]], [spend_id])
                call(actions, body={"action": "reopen", "note": "A late billing revision needs review.", "expected_version": 4})
                viewer = call(spend_link, actor="reviewer")[1]
                self.assertFalse(viewer["can_write"])
                self.assertEqual((viewer["issue"]["status"], viewer["issue"]["owner_subject"]), ("open", "project-owner"))
                self.assertEqual([event["kind"] for event in viewer["history"]], ["created", "assigned", "noted", "resolved", "reopened"])
                self.assertEqual([event["version"] for event in viewer["history"]], [1, 2, 3, 4, 5])
                _, exported, disposition = call(spend_link + "/export", actor="reviewer")
                self.assertIn(spend_id, disposition)
                self.assertEqual(exported["evidence"], spend_before)
                self.assertEqual(exported["history"], viewer["history"])
                self.assertEqual(self.db.execute("SELECT actor, version FROM issue_exports").fetchall(), [("reviewer", 5)])

    def write_attempt(self, digit, picodollars, account, *, provider="openai", reservation=False, project="local",
                      customer="unattributed"):
        event = example_event(digit * 32)
        event.update(
            provider=provider, provider_account=account, project_id=project,
            started_at=f"{FIRST}T23:59:59Z", finished_at=f"{SECOND}T00:00:01Z",
            cost_pico_usd=picodollars, cost_status="priced" if picodollars is not None else "missing_usage",
        )
        event["tags"]["customer"] = customer
        if not reservation:
            event.pop("reservation")
        entries = [(b"1-0", {b"event": json.dumps(event).encode()})]
        self.assertEqual(persist_batch(self.db, ROOT / "prices", entries), [])

    def daily_costs(self):
        return self.db.execute(
            "SELECT day_utc, amount_usd, list_amount_usd, run_id FROM provider_daily_costs ORDER BY day_utc",
        ).fetchall()
