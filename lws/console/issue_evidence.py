"""Capture the financial data observed when an investigator opens an issue."""

import json
from decimal import Decimal
from hashlib import sha256

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from .console_data import billing_revision, request_rows
from .investigation import compare_spend


def json_payload(value):
    return jsonable_encoder(value, custom_encoder={Decimal: lambda number: format(number, "f")})


def evidence_digest(value):
    raw = json.dumps(json_payload(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(raw.encode()).hexdigest()


def snapshot_spend(cursor, project, source, windows):
    if not cursor.execute("SELECT has_table_privilege('requests', 'SELECT') AS allowed").fetchone()["allowed"]:
        raise HTTPException(403, "Ledger access required")
    tags = source.tags()
    comparison = compare_spend(cursor, project, windows, source.provider, source.dimension, tags)
    if evidence_digest(comparison) != source.fingerprint:
        raise HTTPException(409, "Spend changed since this comparison was loaded. Refresh the comparison and try again.")
    selected = comparison["total"]
    drill_provider = source.provider
    if source.contributor is not None:
        selected = next((row for row in comparison["groups"] if row["label"] == source.contributor), None)
        if selected is None:
            raise HTTPException(422, "Choose a contributor in the comparison")
        if source.dimension == "provider":
            drill_provider = source.contributor
        else:
            tags[source.dimension] = source.contributor
    samples = {}
    for period in ("previous", "current"):
        rows, next_page, totals = request_rows(
            cursor, project, getattr(windows, f"{period}_start"), getattr(windows, f"{period}_end"),
            drill_provider, tags, "",
        )
        samples[period] = {"requests": rows, "totals": totals, "has_more": next_page is not None}
    return {
        "schema_version": 1,
        "currency": "USD",
        "source_filters": {"provider": source.provider, "tags": source.tags()},
        "comparison": comparison,
        "selected_contributor": source.contributor,
        "selected_totals": selected,
        "request_filters": {"provider": drill_provider, "tags": tags},
        "request_samples": samples,
    }


def snapshot_billing(cursor, project, source):
    row = billing_revision(cursor, project, source.provider, source.scope_id, source.day,
                           source.run_id if source.pinned else None, source.comparison_id if source.pinned else None)
    if not row:
        raise HTTPException(404, "Billing day not found in this project")
    if row["run_id"] != str(source.run_id):
        raise HTTPException(409, "Billing data changed. Refresh the billing day and try again.")
    if source.comparison_id and str(source.comparison_id) != row["comparison_id"]:
        raise HTTPException(409, "Comparison changed. Reload the report.")
    if source.finding == "source" and (str(source.api_run_id), str(source.csv_run_id)) != (
            row["api_run_id"], row["csv_run_id"]):
        raise HTTPException(409, "Billing sources changed. Reload the report.")
    if source.finding == "coverage":
        check_id = (row["coverage_check"] or {}).get("id")
        selected = str(source.coverage_check_id) if source.coverage_check_id is not None else None
        if selected != check_id:
            raise HTTPException(409, "Coverage evidence changed. Reload the report.")
    eligible = {
        "gap": row["comparison_status"] in {"over_threshold", "zero_baseline_mismatch"},
        "price": row["ledger_priced_attempts"],
        "source": row["is_current"] and row["source_difference_usd"] is not None,
        "coverage": (row["coverage_status"] == "mismatch" or row["unresolved_attempts"]
                     or row["comparison_status"] == "ledger_missing"),
    }
    if not eligible[source.finding]:
        raise HTTPException(422, "This report lacks evidence for the selected finding")
    return {"schema_version": 2, "currency": "USD", "finding": source.finding, "billing_day": row}
