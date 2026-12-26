"""Shared Postgres access for the ledger writer, billing jobs, and console."""

from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]


def connect(database_url):
    return psycopg.connect(database_url, connect_timeout=2, autocommit=True)


def migrate(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(1145129985)")
        for migration in sorted((ROOT / "db" / "migrations").glob("*.sql")):
            db.execute(migration.read_text())
