"""Run the same synthetic service checks as Compose without containers."""
import json
import os
import socket
import subprocess
import sys
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http.client import HTTPConnection
from unittest.mock import patch
from uuid import uuid4

import yaml
from psycopg.conninfo import make_conninfo

from lws.ledger.check_stream import check as check_stream

from sdks.python.lws import Reporter, RESPONSES
from lws.ledger.test_worker import WriterIntegration
from lws.db import ROOT, connect, migrate


def closed_day(case, ports, db):
    """Trace an independently counted web call and late scheduled job through the real services."""
    today = datetime.now(timezone.utc).date()
    day = today - timedelta(days=2)
    web, job = uuid4().hex, uuid4().hex
    manifest = f"kind,attempt_id\nweb,{web}\njob,{job}\n"

    def http(port, path, payload=None, headers=None):
        connection = HTTPConnection("127.0.0.1", int(ports[port]), timeout=5)
        try:
            connection.request("POST" if payload else "GET", path, payload, headers or {})
            response = connection.getresponse()
            case.assertEqual(response.status, 200)
            return json.load(response)
        finally:
            connection.close()

    def report(identifier, feature):
        reporter = Reporter("http://127.0.0.1:" + ports["COLLECTOR_PORT"], "fixture-local-reporting-only-32-bytes")
        # Date only the synthetic observations in the closed day. Keep the real provider path.
        with patch("sdks.python.lws.utc", return_value=f"{day}T12:00:00Z"), reporter.attempt(
            RESPONSES, "gpt-5.4-mini", attempt_id=identifier, tags={"feature": feature}
        ) as attempt:
            result = http("MOCK_PORT", RESPONSES, b'{"model":"gpt-5.4-mini","input":"fixture-marker"}',
                          {"Authorization": "Bearer fixture-provider", "Content-Type": "application/json"})
            case.assertIs(attempt.observe(result), result)
        case.assertTrue(reporter.close())
        case.assertEqual((reporter.sent, reporter.rejected, reporter.dropped), (1, 0, 0))
        case.wait_for(lambda: db.execute(
            "SELECT 1 FROM reporting_receipts WHERE delivery_id=%s AND attempt_id IS NOT NULL", (identifier,)
        ).fetchone())

    def compare(exit_code):
        command = [sys.executable, "-m", "lws.billing.recompare", "rehearsal", "openai",
                   "proj_fixture", str(day), "--manifest", "-", "--record-coverage"]
        checked = subprocess.run(command, input=manifest, env={"DATABASE_URL": case.dsn}, cwd=ROOT,
                                 timeout=10, text=True, capture_output=True)
        case.assertEqual(checked.returncode, exit_code, checked.stderr)
        check_id = json.loads(checked.stdout)["coverage_check_id"]
        data = http("IDENTITY_PORT", "/api/console?view=reconciliation&project=rehearsal&provider=openai")
        row = next(r for r in data["reports"] if r["day_utc"] == str(day))
        case.assertEqual(row["coverage_check"]["id"], str(check_id))
        case.assertNotIn(job, json.dumps(data))
        return row

    report(web, "summary")
    # Each local mock response reports two input tokens and one output token.
    content = ("provider,scope_id,start_utc,end_utc,currency,cost_basis,amount_usd,generated_at,data_refreshed_at\n"
               f"openai,proj_fixture,{day}T00:00:00Z,{day+timedelta(days=1)}T00:00:00Z,USD,"
               f"project_cost,0.000012,{today}T00:00:00Z,\n").encode()
    query = "?workspace=fixture&project=rehearsal&provider=openai&scope_id=proj_fixture"
    headers = {"X-LWS-Billing": "1", "Content-Type": "text/csv"}
    preview = http("IDENTITY_PORT", "/api/billing/imports/preview" + query, content, headers)
    http("IDENTITY_PORT", "/api/billing/imports/" + preview["preview_id"] + "/confirm" + query, content, headers)
    before = compare(1)
    case.assertEqual(before["coverage_check"]["missing_job"], 1)
    case.assertEqual(Decimal(before["gap_ratio"]), Decimal("0.5"))
    report(job, "scheduled")
    after = compare(0)
    case.assertEqual((after["coverage_status"], Decimal(after["difference_usd"])), ("matched", 0))
    case.assertEqual(before["run_id"], after["run_id"])
    case.assertNotEqual(before["ledger_revision"], after["ledger_revision"])
    pinned = http("IDENTITY_PORT", "/api/billing/revisions" + query + f"&day={day}&run_id={before['run_id']}"
                  f"&comparison_id={before['comparison_id']}")
    case.assertEqual(pinned["selected_revision"]["coverage_check"], before["coverage_check"])
    print("PASS closed day · missing job detected · late job reconciled · previous evidence preserved")


def rehearse(case):
    # Allocate loopback ports without inheriting service credentials.
    ports = {}
    with ExitStack() as stack:
        for key in ("COLLECTOR_PORT", "MOCK_PORT", "IDENTITY_PORT", "CONSOLE_PORT"):
            sock = stack.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            ports[key] = str(sock.getsockname()[1])
    config = yaml.safe_load((ROOT / "deploy/compose/compose.pilot.yaml").read_text())["services"]
    token = config["identity"]["environment"]["LWS_DASHBOARD_PROXY_TOKEN"]

    def start(argv, **env):
        process = subprocess.Popen(argv, cwd=ROOT, env={"PATH": os.environ["PATH"], **env})
        case.addCleanup(case.stop_redis, process)
        return process

    def wait(port):
        def ready():
            try:
                with socket.create_connection(("127.0.0.1", int(port)), timeout=1):
                    return True
            except OSError:
                return False
        case.wait_for(ready)

    def check(mode):
        fixture_ports = {f"FIXTURE_{key}": value for key, value in ports.items()}
        subprocess.run([sys.executable, "testdata/pilot/check.py", mode], cwd=ROOT, env=fixture_ports,
                       timeout=35, check=True)

    db = case.enterContext(connect(case.dsn))
    migrate(db)
    db.execute((ROOT / "testdata/pilot/setup.sql").read_text())
    start([sys.executable, "-m", "lws.console", "--port", ports["CONSOLE_PORT"]],
          LWS_DASHBOARD_PROXY_TOKEN=token, LWS_DASHBOARD_DATABASE_URL=case.dsn, LWS_BILLING_DATABASE_URL=case.dsn, LWS_MODE="dev")
    start([sys.executable, "testdata/pilot/proxy.py"], FIXTURE_CONSOLE="127.0.0.1",
          FIXTURE_CONSOLE_PORT=ports["CONSOLE_PORT"], FIXTURE_IDENTITY_PORT=ports["IDENTITY_PORT"],
          LWS_DASHBOARD_PROXY_TOKEN=token)
    wait(ports["CONSOLE_PORT"])
    wait(ports["IDENTITY_PORT"])
    check("billing-only")
    db.execute((ROOT / "testdata/pilot/direct.sql").read_text())
    redis = "unix://" + str(case.directory / "redis.sock")
    check_stream(case.redis)
    for role in ("lws_auth", "lws_report", "lws_billing", "lws_issue_writer", "lws_writer", "lws_importer"):
        db.execute(f"CREATE ROLE {role} LOGIN")
    for name in ("hosted-pilot", "pilot-partitions"):
        db.execute((ROOT / "db/grants" / (name + ".sql")).read_text())
    start([sys.executable, "-m", "lws.ledger", "--direct"],
          DATABASE_URL=make_conninfo(case.dsn, user="lws_writer"), GW_REDIS_URL=redis)
    feeds = config["collector"]["environment"]["LWS_FEEDS_JSON"]
    assert json.loads(feeds)[0]["id"] == "fixture-feed"
    collector = start([ROOT / ".local/bin/lws-collector"], LWS_FEEDS_JSON=feeds, GW_REDIS_URL=redis,
                      LWS_COLLECTOR_ADDR="127.0.0.1:" + ports["COLLECTOR_PORT"])
    start([sys.executable, "testdata/kubernetes/mock_provider.py"], FIXTURE_MOCK_PORT=ports["MOCK_PORT"])
    wait(ports["MOCK_PORT"])
    wait(ports["COLLECTOR_PORT"])
    check("direct")
    closed_day(case, ports, db)
    case.stop_redis(collector)
    check("disabled")
    case.assertEqual(db.execute("SELECT count(*) FROM requests").fetchone()[0], 3)
    case.assertEqual(db.execute("SELECT count(*) FROM reporting_outcomes WHERE outcome='duplicate'").fetchone()[0], 1)


if __name__ == "__main__":
    fixture = WriterIntegration()
    try:
        fixture.setUp()
        rehearse(fixture)
    finally:
        fixture.doCleanups()
