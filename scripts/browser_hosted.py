"""Exercise Vercel sessions and the Railway billing job against isolated PostgreSQL."""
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
    with patch.dict(os.environ, {**environment, "LWS_SESSION_SECRET": secrets.token_hex(32),
                                 "LWS_MAIL_DRIVER": "console", "VERCEL": "1"}, clear=True):
        from lws.vercel import app
        case.assertTrue(app)
        with console_server() as address:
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
