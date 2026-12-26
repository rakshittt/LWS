"""A headless console rehearsal against a loopback-only, disposable database."""
import os
import secrets
import subprocess
import threading
from datetime import timedelta
from hashlib import sha256
from io import StringIO
from unittest.mock import patch

from lws.billing.corrections import process_next
from lws.billing.coverage import record_coverage, verify_manifest
from lws.billing.providers import midnight
from lws.billing.test_worker import FIRST, THIRD, PostgresReplayTests, console_server
from lws.db import connect


def run(case, *, hosted=False):
    done = threading.Event()

    def jobs():
        with connect(os.environ["LWS_FINANCE_DATABASE_URL"]) as db:
            while not done.wait(0.1):
                process_next(db)

    with case.console_environment(), patch.dict(os.environ, {
        "LWS_BILLING_DATABASE_URL": case.dsn,
        "LWS_FINANCE_DATABASE_URL": case.dsn,
        "LWS_ISSUES_DATABASE_URL": case.dsn,
    }), patch("lws.console.dashboard.datetime") as clock, patch("lws.console.corrections.datetime") as admin_clock:
        admin_clock.now.return_value = clock.now.return_value = midnight(THIRD + timedelta(days=1))
        case.db.execute("""
            INSERT INTO console_memberships VALUES ('local-workspace','second-admin','admin');
            GRANT SELECT ON requests,spend_issues,issue_evidence,issue_events TO lws_console_fixture;
        """)
        if hosted:
            from scripts.browser_hosted import setup_roles

            os.environ.update(setup_roles(case), LWS_MODE="pilot", LWS_SESSION_SECRET=secrets.token_hex(32),
                              LWS_COOKIE_SECURE="true", LWS_MAIL_DRIVER="console")
            for user in ("fixture-user", "second-admin"):
                case.db.execute("""
                    INSERT INTO pilot_invitations(code_sha256,email,workspace_id,project_id,role)
                    VALUES (%s,%s,'local-workspace','local','admin')
                """, (sha256((user + "-fixture-invitation-32-characters").encode()).hexdigest(), user + "@example.test"))
        run_id = case.seed_correction()
        with case.db.transaction(), case.db.cursor() as cursor:
            revision = cursor.execute("SELECT revision_id FROM ledger_comparisons WHERE day_utc=%s",
                                      (FIRST,)).fetchone()[0]
            source = StringIO("kind,attempt_id\n" + "".join(f"web,{str(i)*32}\n" for i in range(1, 4))
                              + "job," + "4"*32 + "\n")
            record_coverage(cursor, revision, verify_manifest(cursor, revision, source))
        with console_server() as address:
            thread = threading.Thread(target=jobs, daemon=True)
            thread.start()
            try:
                subprocess.run(["node", "scripts/browser_finance.mjs", str(address[1]), str(run_id), str(FIRST),
                                "hosted" if hosted else "proxy"],
                               check=True, timeout=90)
            finally:
                done.set()
                thread.join(5)
        assert case.db.execute("SELECT sum(cost_pico_usd) FROM accounting_requests").fetchone()[0] == 990*10**12


if __name__ == "__main__":
    fixture = PostgresReplayTests()
    try:
        fixture.setUp()
        run(fixture, hosted=os.getenv("LWS_MODE") == "pilot")
    finally:
        fixture.doCleanups()
