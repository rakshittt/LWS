"""Local batch preview and atomic ledger publication. Only Go calculates call prices."""

import hashlib
import json
import os
import subprocess
from datetime import timezone

import yaml
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from lws.db import ROOT, connect
from .ledger import lock_day, refresh_day

ENGINE = "lws-pricing-v1"
BATCH_SIZE = 200


def days(cursor, draft):
    return cursor.execute("""
        SELECT d.*, c.revision_id,c.run_id,c.ledger_usd,c.difference_usd,c.ledger_unattributed_usd,
               b.amount_usd AS billed_usd, l.provider_account
        FROM correction_days d JOIN ledger_comparisons c ON c.id=d.comparison_id
        JOIN ledger_revisions l ON l.id=c.revision_id
        JOIN provider_daily_cost_revisions b ON (b.provider,b.scope_id,b.day_utc,b.run_id)=
            (c.provider,c.scope_id,c.day_utc,c.run_id)
        WHERE d.correction_id=%s ORDER BY d.day_utc
    """, (draft["id"],)).fetchall()


def current(cursor, draft, *, lock=False):
    if draft["calculator"] != ENGINE:
        return False
    if not cursor.execute("""
        SELECT 1 FROM console_memberships WHERE workspace_id=%s AND subject=%s AND role='admin'
    """, (draft["workspace_id"], draft["actor"])).fetchone():
        return False
    key = (draft["project_id"], draft["provider"], draft["scope_id"])
    if lock:
        # Serialize a primary-source switch with the exact preview being published.
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 4))", (draft["scope_id"],))
    selected = days(cursor, draft)
    if len(selected) != (draft["end_day"] - draft["start_day"]).days + 1:
        return False
    for row in selected:
        day = row["day_utc"]
        if lock:
            lock_day(cursor, (*key, day))
        state = cursor.execute("""
            SELECT (SELECT max(id) FROM ledger_revisions
                     WHERE (project_id,provider,scope_id,day_utc)=(%s,%s,%s,%s)) AS revision,
                   coalesce(policy.id,0) AS selection,
                   CASE WHEN policy.source='csv' THEN csv.run_id ELSE api.run_id END AS run_id
            FROM console_billing_scopes b
            LEFT JOIN LATERAL (
                SELECT id,source FROM billing_source_selections s
                WHERE (s.project_id,s.provider,s.scope_id)=(b.project_id,b.provider,b.scope_id)
                  AND effective_from<=%s ORDER BY effective_from DESC,id DESC LIMIT 1
            ) policy ON true
            LEFT JOIN billing_csv_heads csv ON (csv.project_id,csv.provider,csv.scope_id,csv.day_utc)=
                 (b.project_id,b.provider,b.scope_id,%s)
            LEFT JOIN provider_daily_costs api ON (api.provider,api.scope_id,api.day_utc)=(b.provider,b.scope_id,%s)
            WHERE (b.project_id,b.provider,b.scope_id)=(%s,%s,%s)
        """, (*key, day, day, day, day, *key)).fetchone()
        if not state or (state["revision"], state["selection"], state["run_id"]) != (
            row["revision_id"], row["selection_id"], row["run_id"]
        ):
            return False
        if cursor.execute("""
            SELECT 1 FROM requests r WHERE project_id=%s AND provider=%s AND provider_account=%s
            AND start_day_utc=%s AND NOT EXISTS (
                SELECT FROM ledger_members m WHERE m.revision_id=%s AND m.attempt_id=r.attempt_id)
            LIMIT 1
        """, (key[0],key[1],row["provider_account"],day,row["revision_id"])).fetchone():
            return False
    return True


def revised_book(cursor, draft, original):
    book = yaml.safe_load(original["yaml_body"])
    model = next(m for m in book["models"] if m["provider"] == draft["provider"] and draft["model"] in m["ids"])
    tier = model["tiers"][draft["tier"]]
    rates = tier["long_context_rates" if draft["long_context"] else "rates"]
    if draft["component"] not in rates:
        raise ValueError("unknown price component")
    rates[draft["component"]] = draft["rate_usd_per_million"]
    model["source"] = draft["rate_source"]
    # Limit the derived book to this model. Other aliases retain their own price version.
    model["ids"] = [draft["model"]]
    book["models"] = [model]
    book["version"] = f'correction-{draft["id"]}-{original["sha256"][:16]}'
    book["effective_from"] = original["effective_from"].astimezone(timezone.utc).isoformat()
    body = yaml.safe_dump(book, sort_keys=False)
    digest = hashlib.sha256(body.encode()).hexdigest()
    cursor.execute("""
        INSERT INTO correction_books VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
    """, (draft["id"],book["version"],digest,body,original["effective_from"]))
    return body, book["version"], digest


def calculate(cursor, draft, day, original, batch):
    body, version, digest = revised_book(cursor, draft, original)
    payload = {"original": original["yaml_body"], "proposed": body, "day": {
        "day_utc": str(day), "provider": draft["provider"], "scope_id": draft["scope_id"],
        "bill_pico_usd": 0, "price_version": original["version"], "price_sha256": original["sha256"],
        "attempts": [{"attempt_id": row["attempt_id"], "started_at": row["started_at"].isoformat(),
                      "served_model": draft["model"], "service_tier": draft["tier"],
                      "usage": row["usage"], "cost_pico_usd": row["cost_pico_usd"]} for row in batch],
    }}
    executable = os.environ.get("LWS_REPLAY_BIN") or ROOT / ".local/bin/lws-replay"
    result = subprocess.run([executable, "--batch"], input=json.dumps(payload).encode(), capture_output=True,
                            timeout=30, check=True, env={})
    output = json.loads(result.stdout)
    if output["proposed_sha256"] != digest:
        raise ValueError("book mismatch")
    for before, attempt in zip(batch, output["attempts"], strict=True):
        after = attempt["proposed"]
        if before["attempt_id"] != attempt["attempt_id"] or after["cost_status"] != "priced":
            raise ValueError("unsupported calculation")
        yield (draft["id"],day,before["attempt_id"],before["cost_pico_usd"],after["cost_pico_usd"],
               Jsonb(attempt["original"]["cost_evidence"]),Jsonb(after["cost_evidence"]),
               original["version"],original["sha256"],version,digest,
               "changed" if attempt["delta_pico_usd"] else "unchanged")


def generate(cursor, draft):
    if draft["reversal_of"]:
        cursor.execute("""
            INSERT INTO correction_changes
            SELECT %s,day_utc,attempt_id,after_pico,before_pico,after_evidence,before_evidence,
                   new_version,new_sha,old_version,old_sha,'changed'
            FROM correction_changes WHERE correction_id=%s AND outcome='changed'
        """, (draft["id"],draft["reversal_of"]))
        return
    for day in days(cursor, draft):
        key = (draft["id"],day["day_utc"])
        selection = (day["revision_id"],day["day_utc"],draft["model"],draft["tier"])
        cursor.execute("""
            INSERT INTO correction_changes (correction_id,day_utc,attempt_id,before_pico,before_evidence,
                                            old_version,old_sha,outcome)
            SELECT %s,%s,m.attempt_id,m.cost_pico_usd,m.cost_evidence,m.price_version,m.price_sha256,'unresolved'
            FROM ledger_members m JOIN requests r ON (r.start_day_utc,r.attempt_id)=(m.day_utc,m.attempt_id)
            WHERE m.revision_id=%s AND m.day_utc=%s AND coalesce(r.served_model,r.requested_model)=%s
              AND coalesce(r.service_tier,'default')=%s AND
              (m.cost_status<>'priced' OR r.usage IS NULL OR r.served_model IS NULL OR r.service_tier IS NULL)
        """, (*key,*selection))
        with cursor.connection.cursor(name="eligible", row_factory=dict_row) as reader:
            reader.execute("""
                SELECT r.attempt_id,r.started_at,r.usage,m.cost_pico_usd,m.price_version
                FROM ledger_members m JOIN requests r ON (r.start_day_utc,r.attempt_id)=(m.day_utc,m.attempt_id)
                WHERE m.revision_id=%s AND m.day_utc=%s AND r.served_model=%s AND r.service_tier=%s
                AND m.cost_status='priced' AND r.usage IS NOT NULL ORDER BY m.price_version,m.attempt_id
            """, selection)
            while rows := reader.fetchmany(BATCH_SIZE):
                for version in sorted({row["price_version"] for row in rows}):
                    original = cursor.execute("SELECT * FROM price_versions WHERE version=%s", (version,)).fetchone()
                    batch = [row for row in rows if row["price_version"] == version]
                    values = list(calculate(cursor, draft, day["day_utc"], original, batch))
                    cursor.executemany("""
                        INSERT INTO correction_changes VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """, values)


def preview_hash(cursor, draft):
    digest = hashlib.sha256()
    for query in (
        """SELECT workspace_id,project_id,issue_id,actor,provider,scope_id,start_day,end_day,model,tier,component,long_context,
                  rate_usd_per_million,reason,rate_source,calculator,reversal_of FROM corrections WHERE id=%s""",
        # The resulting publication ID is not an input to the approved preview.
        "SELECT correction_id,day_utc,comparison_id,selection_id FROM correction_days WHERE correction_id=%s ORDER BY day_utc",
        "SELECT * FROM correction_books WHERE correction_id=%s ORDER BY version",
        "SELECT * FROM correction_changes WHERE correction_id=%s ORDER BY day_utc,attempt_id",
    ):
        with cursor.connection.cursor(name="evidence", row_factory=dict_row) as reader:
            reader.execute(query, (draft["id"],))
            for row in reader:
                if "effective_from" in row:
                    row["effective_from"] = row["effective_from"].astimezone(timezone.utc)
                digest.update(json.dumps(row, sort_keys=True, default=str, separators=(",", ":")).encode() + b"\n")
    return digest.hexdigest()


def process_next(db):
    with db.transaction(), db.cursor(row_factory=dict_row) as cursor:
        draft = cursor.execute("""
            SELECT * FROM corrections WHERE status='queued' ORDER BY created_at LIMIT 1 FOR UPDATE SKIP LOCKED
        """).fetchone()
        if not draft:
            return False
        digest = None
        try:
            with db.transaction():
                generate(cursor, draft)
                digest = preview_hash(cursor, draft)
                status = "ready" if current(cursor, draft) else "stale"
        except (ValueError, KeyError, TypeError, OSError, StopIteration, yaml.YAMLError, subprocess.SubprocessError):
            status = "failed"
        cursor.execute("UPDATE corrections SET status=%s,preview_digest=%s,version=version+1 WHERE id=%s",
                       (status,digest,draft["id"]))
        return True


if __name__ == "__main__":
    with connect(os.environ["LWS_FINANCE_DATABASE_URL"]) as db:
        while process_next(db):
            pass


def publish(cursor, draft):
    """Called only by an authorized action holding the workspace and correction locks."""
    cursor.execute("""
        INSERT INTO price_versions(version,sha256,effective_from,currency,yaml_body)
        SELECT version,sha256,effective_from,'USD',yaml_body FROM correction_books
        WHERE correction_id=%s
    """, (draft["id"],))
    published = []
    for day in days(cursor, draft):
        key = (draft["project_id"], draft["provider"], draft["scope_id"], day["day_utc"])
        revision = cursor.execute("""
            INSERT INTO ledger_revisions(project_id,provider,scope_id,day_utc,provider_account,parent_id,reason)
            VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id
        """, (*key,day["provider_account"],day["revision_id"],
              "reversal" if draft["reversal_of"] else "correction")).fetchone()["id"]
        cursor.execute("""
            INSERT INTO ledger_members(revision_id,day_utc,attempt_id,cost_pico_usd,cost_status,
                                       price_version,price_sha256,cost_evidence)
            SELECT %s,m.day_utc,m.attempt_id,coalesce(c.after_pico,m.cost_pico_usd),m.cost_status,
                   coalesce(c.new_version,m.price_version),coalesce(c.new_sha,m.price_sha256),
                   coalesce(c.after_evidence,m.cost_evidence)
            FROM ledger_members m LEFT JOIN correction_changes c
              ON (c.correction_id,c.day_utc,c.attempt_id)=(%s,m.day_utc,m.attempt_id) AND c.outcome='changed'
            WHERE m.revision_id=%s
        """, (revision,draft["id"],day["revision_id"]))
        cursor.execute("""
            UPDATE correction_days SET published_revision=%s WHERE correction_id=%s AND day_utc=%s
        """, (revision,draft["id"],day["day_utc"]))
        with cursor.connection.cursor() as writer:
            if refresh_day(writer, key) != revision:
                raise ValueError("revision changed during publication")
        published.append(str(revision))
    return published
