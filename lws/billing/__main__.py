import argparse
import logging
import os
from datetime import date, datetime, timedelta, timezone

from psycopg import Error as PostgresError

from lws.db import connect

from .compare import LedgerScope
from .providers import DaySlice, ImportErrorCode
from .worker import BillingScope, run_import

ENV = {
    "openai": ("LWS_OPENAI_PROJECT_ID", "OPENAI_ADMIN_KEY"),
    "anthropic": ("LWS_ANTHROPIC_WORKSPACE_ID", "ANTHROPIC_ADMIN_KEY"),
}


def main():
    parser = argparse.ArgumentParser(description="Import scoped daily provider billing totals")
    parser.add_argument("provider", choices=ENV)
    parser.add_argument("--start-day", type=date.fromisoformat, help="inclusive UTC date")
    parser.add_argument("--end-day", type=date.fromisoformat, help="exclusive UTC date (defaults to today)")
    parser.add_argument("--ledger-account", help="gateway provider account alias to reconcile")
    parser.add_argument("--ledger-since", type=date.fromisoformat, help="first UTC day of the scope mapping")
    parser.add_argument("--require-mapping", action="store_true", help="require the assigned hosted pilot project")
    args = parser.parse_args()
    if (args.ledger_account is None) != (args.ledger_since is None):
        parser.error("--ledger-account and --ledger-since must be given together")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    scope_env, key_env = ENV[args.provider]
    database_url = os.environ.get("DATABASE_URL")
    scope_id = os.environ.get(scope_env)
    admin_key = os.environ.get(key_env)
    project = os.getenv("LWS_BILLING_PROJECT_ID") if args.require_mapping else None
    if args.require_mapping and (not project or args.ledger_account is not None):
        parser.error("Hosted sync requires LWS_BILLING_PROJECT_ID and uses the configured accounting feed")
    if not all((database_url, scope_id, admin_key)):
        logging.error("Set DATABASE_URL, %s, and %s", scope_env, key_env)
        return 1

    today = datetime.now(timezone.utc).date()
    end = args.end_day or today
    try:
        if end > today:
            raise ValueError("import range must contain only closed UTC days")
        days = DaySlice(args.start_day or end - timedelta(days=7), end)
        scope = BillingScope(args.provider, scope_id)
        ledger = LedgerScope(args.ledger_account, args.ledger_since) if args.ledger_account is not None else None
    except (ValueError, OverflowError):
        logging.error("Use a valid billing scope and a range of 1 to 31 closed UTC days")
        return 1

    try:
        with connect(database_url) as db:
            run_id = run_import(db, scope, admin_key, days, ledger=ledger, expected_project=project)
    except ImportErrorCode as exc:
        logging.error("%s billing import failed (%s)", args.provider, exc)
        return 1
    except (OSError, PostgresError, ValueError):
        logging.error("%s billing import failed (database_error)", args.provider)
        return 1
    logging.info("%s billing import finished (run %s)", args.provider, run_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
