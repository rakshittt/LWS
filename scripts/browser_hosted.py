"""Exercise Vercel sessions and the Railway billing job against isolated PostgreSQL."""
from http.client import HTTPConnection
import json
import os
import secrets
import subprocess
import sys
from unittest.mock import patch

from psycopg.conninfo import make_conninfo

from lws.billing.test_worker import (DAYS, FIRST, KEY, OPENAI, SECOND, PostgresReplayTests,
                                     ProviderFixture, console_server, openai_bucket, page)
from lws.billing.worker import run_import
from lws.billing.providers import ImportErrorCode
from lws.db import ROOT, connect

ROLES = {
    "LWS_SAAS_DATABASE_URL": "lws_auth",
    "LWS_DASHBOARD_DATABASE_URL": "lws_report",
    "LWS_BILLING_DATABASE_URL": "lws_billing",
    "LWS_ISSUES_DATABASE_URL": "lws_issue_writer",
    "LWS_FINANCE_DATABASE_URL": "lws_finance",
}


def setup_roles(case):
    for role in (*ROLES.values(), "lws_writer", "lws_importer"):
        case.db.execute(f"CREATE ROLE {role} LOGIN")
    for filename in ("hosted-pilot", "finance", "pilot-partitions"):
        case.db.execute((ROOT / "db/grants" / (filename + ".sql")).read_text())
    return {key: make_conninfo(case.dsn, user=role) for key, role in ROLES.items()}


def exercise(case):
    def operator(*args, status=0, **env):
        call = subprocess.run([sys.executable, "-m", "lws.pilot", *args], cwd=ROOT, capture_output=True,
                              env={"LWS_PILOT_SETUP_DATABASE_URL": case.dsn, **env}, text=True, timeout=12)
        case.assertEqual(call.returncode, status, call.stderr[-240:])
        for value in env.values():
            case.assertNotIn(value, call.stdout + call.stderr)
        return call.stdout

    environment = setup_roles(case)
    node_environment = {key: os.environ[key] for key in ("PATH", "HOME")}
    mapping = ("first", "team01", "openai", "proj_fixture")
    operator("setup", *mapping)
    operator("setup", *mapping)
    operator("setup", "second", "team02", "openai", "proj_other")
    operator("setup", "second", "team02", "openai", "proj_fixture", status=2)
    feed = operator("feed", *mapping, "sdk01", LWS_FEED_TOKEN=secrets.token_hex(32))
    case.assertEqual(json.loads(feed)[0]["project_id"], "team01")
    for role in ("admin", "viewer"):
        operator("invite", *mapping[:2], role + "@example.test", "--role", role,
                 LWS_INVITE_CODE=role + "-synthetic-fixture-only-32-characters")
    with connect(make_conninfo(case.dsn, user="lws_importer")) as importer:
        fixture = ProviderFixture(case, (200, {"id": OPENAI.scope_id}), (200, page([openai_bucket(FIRST, SECOND, 1000)])))
        with case.assertRaisesRegex(ImportErrorCode, "billing_project_mismatch"):
            run_import(importer, OPENAI, KEY, DAYS, http=fixture.http, expected_project="team02")
        run_import(importer, OPENAI, KEY, DAYS, http=fixture.http, expected_project="team01")
    environment.update(
        LWS_SESSION_SECRET=secrets.token_hex(32), LWS_MAIL_DRIVER="console", VERCEL="1",
        VERCEL_URL="pilot-abc123-team.vercel.app", VERCEL_PROJECT_PRODUCTION_URL="pilot.vercel.app",
        VERCEL_BRANCH_URL="pilot-git-main-team.vercel.app",
        LWS_DASHBOARD_HOSTS="console.example.org, *.vercel.app, *", LWS_ALLOW_ANY_HOST="1",
    )
    with patch.dict(os.environ, environment, clear=True):
        from lws.vercel import app
        case.assertTrue(app)
        with console_server() as address:
            for host, expected in (
                ("pilot.vercel.app", 200), ("pilot-abc123-team.vercel.app", 200),
                ("pilot-git-main-team.vercel.app", 200), ("console.example.org", 200),
                ("unrelated.vercel.app", 400), ("pilot.vercel.app.example.org", 400),
            ):
                connection = HTTPConnection(*address, timeout=5)
                try:
                    connection.request("GET", "/", headers={"Host": host, "X-Forwarded-Host": "pilot.vercel.app"})
                    response = connection.getresponse()
                    case.assertEqual(response.status, expected, host)
                    response.read()
                finally:
                    connection.close()
            print("PASS Vercel production, branch, deployment and custom hosts, unrelated hosts rejected")
            subprocess.run(["node", "scripts/browser_hosted.mjs", str(address[1])], cwd=ROOT,
                           env=node_environment, check=True, timeout=60)
    case.assertEqual(case.db.execute("SELECT count(*) FROM provider_credentials").fetchone()[0], 0)
    case.assertEqual(case.db.execute("SELECT count(*) FROM pilot_invitations WHERE redeemed_at IS NOT NULL").fetchone()[0], 2)
    case.assertEqual(case.db.execute("SELECT count(*) FROM reporting_cutovers").fetchone()[0], 1)


if __name__ == "__main__":
    fixture = PostgresReplayTests()
    try:
        fixture.setUp()
        exercise(fixture)
    finally:
        fixture.doCleanups()
