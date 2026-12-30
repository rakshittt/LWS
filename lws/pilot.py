"""One-time administration for an isolated hosted pilot. No provider keys required."""
import argparse
import hashlib
import json
import os
import re

import psycopg

from .billing.worker import BillingScope
from .db import connect


def identifier(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,64}", value):
        raise argparse.ArgumentTypeError("Use 2–64 letters, numbers, underscores or hyphens")
    return value


def digest(name):
    secret = os.environ.get(name, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", secret):
        raise ValueError("Missing or invalid secret")
    return hashlib.sha256(secret.encode()).hexdigest()


def provision(cursor, args):
    key = (args.workspace, args.project)
    if args.action == "setup":
        cursor.execute("INSERT INTO console_workspaces VALUES (%s,%s) ON CONFLICT DO NOTHING",
                       (args.workspace, args.workspace))
        cursor.execute("INSERT INTO console_projects VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                       (args.project, args.workspace, args.project))
    if not cursor.execute("SELECT 1 FROM console_projects WHERE workspace_id=%s AND id=%s", key).fetchone():
        raise ValueError("Project is not in this workspace")
    if args.action == "invite":
        email = args.email.strip().lower()
        if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise ValueError("Invalid email")
        cursor.execute("""
            INSERT INTO pilot_invitations(code_sha256,email,workspace_id,project_id,role)
            VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT (email) DO UPDATE SET code_sha256=excluded.code_sha256, expires_at=excluded.expires_at
            WHERE pilot_invitations.redeemed_at IS NULL
              AND (pilot_invitations.workspace_id,pilot_invitations.project_id,pilot_invitations.role)
                  =(excluded.workspace_id,excluded.project_id,excluded.role)
            RETURNING 1
        """, (digest("LWS_INVITE_CODE"), email, *key, args.role))
        if not cursor.fetchone():
            raise ValueError("Cannot replace an accepted or conflicting invitation")
        return
    BillingScope(args.provider, args.scope)
    mapping = (args.provider, args.scope, args.project)
    if args.action == "setup":
        cursor.execute("INSERT INTO console_billing_scopes VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", mapping)
    if not cursor.execute("""
        SELECT 1 FROM console_billing_scopes WHERE (provider,scope_id,project_id)=(%s,%s,%s)
    """, mapping).fetchone():
        raise ValueError("Billing scope conflict")
    if args.action == "feed":
        token_sha256 = digest("LWS_FEED_TOKEN")
        feed = (args.feed, args.project, args.provider, args.scope, args.kind, token_sha256)
        cursor.execute("""
            INSERT INTO reporting_feeds (id,project_id,provider,scope_id,kind,token_sha256)
            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
        """, feed)
        if not cursor.execute("""
            SELECT 1 FROM reporting_feeds
            WHERE (id,project_id,provider,scope_id,kind)=(%s,%s,%s,%s,%s)
              AND (token_sha256 IS NULL OR token_sha256=%s)
        """, (*feed[:5], token_sha256)).fetchone():
            raise ValueError("Feed conflict")
        cursor.execute("""
            UPDATE reporting_feeds SET token_sha256=%s
            WHERE id=%s AND token_sha256 IS NULL
        """, (token_sha256, args.feed))
        return {"id": args.feed, "project_id": args.project, "provider": args.provider,
                "scope_id": args.scope, "sha256": token_sha256}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for command in ("setup", "invite", "feed"):
        sub = actions.add_parser(command)
        sub.add_argument("workspace", type=identifier)
        sub.add_argument("project", type=identifier)
        if command == "invite":
            sub.add_argument("email")
            sub.add_argument("--role", choices=("admin", "investigator", "viewer"), required=True)
        else:
            sub.add_argument("provider", choices=("openai", "anthropic"))
            sub.add_argument("scope")
        if command == "feed":
            sub.add_argument("feed", type=identifier)
            sub.add_argument("--kind", choices=("sdk", "records"), default="sdk")
    args = parser.parse_args()
    try:
        with connect(os.environ["LWS_PILOT_SETUP_DATABASE_URL"]) as db, db.transaction(), db.cursor() as cursor:
            config = provision(cursor, args)
    except (KeyError, ValueError, psycopg.Error):
        parser.error("Check the isolated setup connection, grants, project mapping, invitation and feed configuration")
    if config:
        print(json.dumps([config]))  # Only the token digest belongs on the collector.


if __name__ == "__main__":
    main()
