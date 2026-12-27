"""Check the synthetic service path inside Compose or the disposable kind namespace."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlencode
from http.client import HTTPConnection
import json
import os
import sys
import time
from uuid import uuid4

mode = sys.argv[1]
assert mode in ("billing-only", "direct", "disabled")
cluster = len(sys.argv) > 2 and sys.argv[2] == "kind"


def request(host, port, path, payload=None, token=None):
    # Kubernetes can inject IDENTITY_PORT as a tcp:// URL for the identity service.
    if not cluster and "FIXTURE_IDENTITY_PORT" in os.environ:
        service = {"mock-provider": "MOCK", "identity": "IDENTITY", "collector": "COLLECTOR"}[host]
        host, port = "127.0.0.1", int(os.environ[f"FIXTURE_{service}_PORT"])
    connection = HTTPConnection(host, port, timeout=5)
    headers = {"Host": "localhost", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        if path.startswith("/api/billing/"):
            headers["X-LWS-Billing"] = "1"
        if isinstance(payload, bytes):
            headers["Content-Type"] = "text/csv"
            body = payload
        else:
            body = json.dumps(payload) if payload else None
        connection.request("POST" if payload else "GET", path, body, headers)
        response = connection.getresponse()
        assert response.status == 200, (host, response.status)
        return json.load(response)
    finally:
        connection.close()


def console(view):
    return request("identity", 8089, "/api/console?project=rehearsal&view=" + view)


def wait_for(predicate):
    for _ in range(60):
        try:
            if predicate():
                return
        except (OSError, AssertionError):
            pass
        time.sleep(1)
    raise RuntimeError("Local services did not reach the expected state")


if mode != "disabled":
    wait_for(lambda: console("sources")["scope"]["project_id"] == "rehearsal")
if mode == "billing-only":
    assert not console("sources")["feeds"]
    today = datetime.now(timezone.utc).date()
    day, end = today - timedelta(days=3), today - timedelta(days=2)
    for provider, scope, basis in (("openai", "proj_fixture", "project_cost"),
                                   ("anthropic", "wrkspc_fixture", "messages_post_discount_pre_credit")):
        target = dict(workspace="fixture", project="rehearsal", provider=provider, scope_id=scope)
        watermark = f"{end}T00:00:00Z" if provider == "anthropic" else ""
        content = ("provider,scope_id,start_utc,end_utc,currency,cost_basis,amount_usd,generated_at,data_refreshed_at\n"
                   f"{provider},{scope},{day}T00:00:00Z,{end}T00:00:00Z,USD,{basis},1040.00,"
                   f"{today}T00:00:00Z,{watermark}\n").encode()
        prefix = "/api/billing/imports/"
        params = "?" + urlencode(target)
        preview = request("identity", 8089, prefix + "preview" + params, content)
        path = prefix + preview["preview_id"] + "/confirm" + params
        request("identity", 8089, path, content)
        assert request("identity", 8089, path, content)["duplicate"]
        if not any(r["provider"] == provider and r["primary_source"] == "csv"
                   for r in console("reconciliation")["reports"]):
            request("identity", 8089, "/api/billing/sources",
                    target | dict(effective_from=str(day), source="csv", version=0))
    reports = console("reconciliation")["reports"]
    assert {r["provider"] for r in reports if r["ready"] and r["ledger_usd"] is None
            and Decimal(r["amount_usd"]) == 1040} == {"openai", "anthropic"}
else:
    model = "gpt-5.4-mini"
    response = request("mock-provider", 8000, "/v1/responses",
                       {"model": model, "input": "fixture-content-marker"}, "fixture-provider")
    assert response["usage"] == {"input_tokens": 2, "output_tokens": 1}
    if mode == "direct":
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        delivery = uuid4().hex
        metadata = dict(schema_version=2, attempt_id=delivery, request_id=delivery, provider="openai",
                        endpoint="/v1/responses", stream=False, status="ok", requested_model=model,
                        served_model=response["model"], usage=response["usage"], started_at=now, finished_at=now)
        result = request("lws-collector" if cluster else "collector", 8091, "/v1/usage-events",
                         [metadata, metadata], "fixture-local-reporting-only-32-bytes")
        assert result == ["queued", "queued"]
        wait_for(lambda: any(r["request_id"] == delivery and r["cost_status"] == "priced"
                             for r in console("requests")["requests"]))
        rows = console("requests")["requests"]
        assert sum(r["request_id"] == delivery for r in rows) == 1
        assert "fixture-content-marker" not in json.dumps(rows)
print("PASS local service rehearsal", mode)
