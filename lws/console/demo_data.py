"""Public sample console payloads. These never read tenant tables."""

from datetime import datetime, timedelta, timezone

DEMO_SCOPE = {
    "workspace_id": "demo",
    "workspace_name": "Demo workspace",
    "project_id": "demo",
    "project_name": "Sample product",
    "role": "viewer",
    "projects": [{
        "workspace_id": "demo",
        "workspace_name": "Demo workspace",
        "project_id": "demo",
        "project_name": "Sample product",
        "role": "viewer",
    }],
}

PICO = 10**12


def _usd(value):
    return f"{value:.6f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)


def _pico(usd):
    return str(int(round(float(usd) * PICO)))


def _window(days):
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=days - 1)
    return start, end


def _reports(start, end):
    rows = []
    day = end
    samples = [
        ("openai", "proj_demo_openai", "186.420000", "179.880000", "6.540000", "0.0351", "over_threshold"),
        ("anthropic", "wrkspc_demo", "94.110000", "93.640000", "0.470000", "0.0050", "within_threshold"),
        ("openai", "proj_demo_openai", "172.050000", "171.900000", "0.150000", "0.0009", "within_threshold"),
        ("anthropic", "wrkspc_demo", "88.300000", "88.300000", "0.000000", "0.0000", "within_threshold"),
        ("openai", "proj_demo_openai", "41.200000", "40.860000", "0.340000", "0.0083", "provisional"),
    ]
    for index, (provider, scope_id, billed, ledger, difference, gap, status) in enumerate(samples):
        if day < start:
            break
        fetched = datetime(day.year, day.month, day.day, 6, 15, tzinfo=timezone.utc).isoformat()
        rows.append({
            "provider": provider,
            "scope_id": scope_id,
            "day_utc": day.isoformat(),
            "fetched_at": fetched,
            "data_refreshed_at": fetched,
            "currency": "USD",
            "amount_usd": billed,
            "list_amount_usd": billed,
            "cost_basis": "project_cost" if provider == "openai" else "messages_post_discount_pre_credit",
            "provider_requests": 420 - index * 18,
            "comparison_id": str(index + 1),
            "ledger_revision": "12",
            "ledger_usd": ledger,
            "difference_usd": difference,
            "gap_ratio": gap,
            "ledger_unattributed_usd": "8.420000" if index == 0 else "1.100000",
            "comparison_status": "provisional" if status == "provisional" else status,
            "attempts_by_cost_status": {"priced": 400 - index * 10, "unpriced": 2 if index == 0 else 0},
            "cross_midnight_attempts": 1 if index == 0 else 0,
            "latest_run_id": str(20 + index),
            "latest_status": "succeeded",
            "run_id": str(20 + index),
            "import_start_utc": day.isoformat(),
            "import_end_utc": (day + timedelta(days=1)).isoformat(),
            "billing_source": "api",
            "generated_at": fetched,
            "primary_source": "api",
            "is_current": True,
            "primary_missing": False,
            "api_usd": billed,
            "csv_usd": None,
            "csv_run_id": None,
            "api_run_id": str(20 + index),
            "csv_generated_at": None,
            "csv_refreshed": None,
            "api_refreshed": fetched,
            "api_fetched_at": fetched,
            "same_basis": True,
            "source_difference_usd": None,
            "ready": status != "provisional",
            "coverage_status": "mismatch" if index == 0 else "matched",
            "unresolved_attempts": 2 if index == 0 else 0,
            "coverage_check": None,
        })
        day -= timedelta(days=1)
    return rows


def _requests(end):
    started = datetime(end.year, end.month, end.day, 14, 22, tzinfo=timezone.utc)
    rows = [
        ("req_demo_1842", "a1" * 16, "openai", "gpt-4.1", "/v1/chat/completions", "customer-42",
         "post_generation", "text_generation", "18.420000", 3142, 418, 0),
        ("req_demo_1831", "b2" * 16, "anthropic", "claude-sonnet-4", "/v1/messages", "customer-18",
         "idea_repurpose", "text_generation", "9.860000", 2280, 640, 0),
        ("req_demo_1794", "c3" * 16, "openai", "gpt-4.1-mini", "/v1/responses", "unattributed",
         "support_reply", "text_generation", "4.210000", 1860, 220, 0),
        ("req_demo_1760", "d4" * 16, "openai", "gpt-4o-mini-tts", "/v1/audio/speech", "customer-42",
         "voice_brief", "voice_call", "3.540000", 0, 0, 0),
        ("req_demo_1712", "e5" * 16, "openai", "gpt-image-1", "/v1/images/generations", "customer-07",
         "campaign_art", "image_generation", "2.880000", 0, 0, 0),
        ("req_demo_1688", "f6" * 16, "anthropic", "claude-sonnet-4", "/v1/messages", "customer-18",
         "agent_research", "text_generation", "2.140000", 940, 310, 180),
    ]
    payload = []
    for index, (request_id, attempt, provider, model, endpoint, customer, feature, modality, cost, inputs, outputs, reasoning) in enumerate(rows):
        when = (started - timedelta(minutes=17 * index)).isoformat()
        usage = {"input_tokens": inputs, "output_tokens": outputs}
        if reasoning:
            usage["reasoning_tokens"] = reasoning
        payload.append({
            "request_id": request_id,
            "attempt_id": attempt,
            "provider": provider,
            "provider_account": "demo",
            "project_id": "demo",
            "requested_model": model,
            "served_model": model,
            "model": model,
            "endpoint": endpoint,
            "modality": modality,
            "customer": customer,
            "feature": feature,
            "team": "platform" if customer != "unattributed" else "unattributed",
            "env": "production",
            "run_id": "run-2026-demo" if feature == "agent_research" else None,
            "started_at": when,
            "recorded_at": when,
            "status": "succeeded",
            "http_status": 200,
            "ttfb_us": 180000,
            "stream": endpoint.endswith("completions") or endpoint.endswith("messages"),
            "service_tier": "default",
            "usage": usage,
            "cost_pico_usd": _pico(cost),
            "original_pico_usd": _pico(cost),
            "cost_status": "priced",
            "price_version": "demo-2026-12",
            "price_sha256": "demo" + "0" * 60,
            "ledger_revision": None,
            "provider_request_id": "prov_" + request_id,
            "cost_evidence": {
                "charges": [
                    {"component": "input", "tokens": str(inputs or 1), "rate_pico_usd_per_token": "2000000", "cost_pico_usd": _pico(float(cost) * 0.4)},
                    {"component": "output", "tokens": str(outputs or 1), "rate_pico_usd_per_token": "8000000", "cost_pico_usd": _pico(float(cost) * 0.6)},
                ],
            },
        })
    return payload


def _group(label, requests, amount, modality=None):
    row = {
        "label": label,
        "requests": requests,
        "priced": requests,
        "amount_usd": _usd(amount),
        "group_count": 6,
    }
    if modality:
        row["modality"] = modality
    return row


def demo_snapshot(options):
    start, end = _window(options.days)
    reports = _reports(start, end)
    requests = _requests(end)
    billed = sum(float(row["amount_usd"]) for row in reports)
    ledger = sum(float(row["ledger_usd"]) for row in reports)
    payload = {
        "status": "ok",
        "demo": True,
        "permissions": {"ledger": True, "reservations": True, "issue_write": False},
        "start": start.isoformat(),
        "end": end.isoformat(),
        "scope": DEMO_SCOPE,
        "providers": ["openai", "anthropic"],
        "reports": reports,
        "close": {
            "provider_usd": _usd(billed),
            "ledger_usd": _usd(ledger),
            "difference_usd": _usd(billed - ledger),
            "review_days": 1,
            "flagged_days": [reports[0]],
            "coverage": {"matched": 4, "mismatch": 1, "unverified": 0, "unavailable": 0},
            "imports": {
                "last_success": reports[0]["fetched_at"],
                "failed_latest": 0,
                "primary_missing_days": 0,
                "failed_rows": [],
                "primary_missing_rows": [],
            },
            "issues": {"open": 1, "resolved": 2, "latest": [
                {"id": "11111111-1111-1111-1111-111111111111", "title": "OpenAI day is 3.5% above the ledger",
                 "status": "open", "owner_subject": None, "updated_at": reports[0]["fetched_at"]},
            ]},
            "corrections": {"pending": 0, "latest": []},
            "feeds": [],
            "feed_alerts": [],
        },
        "prices": {"available": True, "versions": [
            {"version": "demo-2026-12", "sha256": "demo" + "0" * 60,
             "effective_from": datetime(2026, 12, 1, tzinfo=timezone.utc).isoformat(), "calls": 1840},
        ]},
        "finance": {
            "health": {
                "requests": 1840,
                "priced": 1826,
                "corrected": 0,
                "missing_usage": 8,
                "invalid_usage": 0,
                "unsupported_usage": 0,
                "unpriced": 6,
                "priced_usd": "574.580000",
                "unattributed_feature_usd": "12.400000",
                "unattributed_customer_usd": "18.760000",
            },
            "feature_mix": [
                _group("post_generation", 640, 212.40),
                _group("idea_repurpose", 410, 148.22),
                _group("support_reply", 380, 96.18),
                _group("agent_research", 210, 74.50),
                _group("unattributed", 186, 43.28),
            ],
            "use_case_mix": [
                _group("text_generation", 1510, 498.10, "text_generation"),
                _group("voice_call", 140, 38.20, "voice_call"),
                _group("image_generation", 120, 28.44, "image_generation"),
                _group("embedding", 70, 9.84, "embedding"),
            ],
            "cost_drivers": [
                {"component": "input", "tokens": 4200000, "amount_usd": "246.180000"},
                {"component": "output", "tokens": 980000, "amount_usd": "268.400000"},
                {"component": "cache_read", "tokens": 610000, "amount_usd": "18.200000"},
                {"component": "reasoning", "tokens": 140000, "amount_usd": "41.800000"},
            ],
            "token_drivers": {
                "input_tokens": 4200000,
                "output_tokens": 980000,
                "reasoning_tokens": 140000,
                "cached_read_tokens": 610000,
            },
            "top_models": [
                _group("gpt-4.1", 720, 268.40, "text_generation"),
                _group("claude-sonnet-4", 540, 196.22, "text_generation"),
                _group("gpt-4.1-mini", 310, 48.16, "text_generation"),
                _group("gpt-4o-mini-tts", 140, 38.20, "voice_call"),
            ],
            "top_runs": [
                _group("run-2026-demo", 86, 42.18),
                _group("run-support-441", 54, 18.60),
            ],
            "top_endpoints": [
                _group("/v1/chat/completions", 980, 312.40),
                _group("/v1/messages", 540, 196.22),
                _group("/v1/responses", 150, 27.48),
            ],
            "feature_models": [
                {"feature": "post_generation", "provider": "openai", "model": "gpt-4.1",
                 "amount_usd": "168.200000", "calls": 420, "priced": 420, "complete": True,
                 "inputs": 980000, "cached": 120000, "outputs": 210000},
                {"feature": "idea_repurpose", "provider": "anthropic", "model": "claude-sonnet-4",
                 "amount_usd": "122.440000", "calls": 310, "priced": 310, "complete": True,
                 "inputs": 740000, "cached": 80000, "outputs": 190000},
            ],
            "api_paths": [
                {"endpoint": "/v1/chat/completions", "model": "gpt-4.1", "modality": "text_generation",
                 "requests": 720, "priced": 720, "amount_usd": "268.400000", "avg_usd_per_priced_call": "0.372778"},
                {"endpoint": "/v1/messages", "model": "claude-sonnet-4", "modality": "text_generation",
                 "requests": 540, "priced": 540, "amount_usd": "196.220000", "avg_usd_per_priced_call": "0.363370"},
                {"endpoint": "/v1/audio/speech", "model": "gpt-4o-mini-tts", "modality": "voice_call",
                 "requests": 140, "priced": 140, "amount_usd": "38.200000", "avg_usd_per_priced_call": "0.272857"},
            ],
            "model_use_cases": [
                {"modality": "text_generation", "model": "gpt-4.1", "requests": 720, "priced": 720,
                 "amount_usd": "268.400000", "avg_usd_per_priced_call": "0.372778"},
                {"modality": "text_generation", "model": "claude-sonnet-4", "requests": 540, "priced": 540,
                 "amount_usd": "196.220000", "avg_usd_per_priced_call": "0.363370"},
                {"modality": "voice_call", "model": "gpt-4o-mini-tts", "requests": 140, "priced": 140,
                 "amount_usd": "38.200000", "avg_usd_per_priced_call": "0.272857"},
            ],
            "insights": [
                {"title": "Chat Completions is the costliest path",
                 "detail": "gpt-4.1 on /v1/chat/completions accounts for $268.40 of sample spend.",
                 "action": "Open Calls", "href": "?view=requests&endpoint=/v1/chat/completions"},
                {"title": "Customer tags are missing on $18.76",
                 "detail": "Unattributed sample calls hide which account drove the spend.",
                 "action": "Review attribution", "href": "?view=spend&dimension=customer"},
            ],
        },
        "costly_requests": requests[:4],
        "ledger": [
            {"amount_usd": "574.580000", "requests": 1840, "priced": 1826},
        ],
        "groups": [
            _group("customer-42", 640, 212.40),
            _group("customer-18", 510, 176.22),
            _group("customer-07", 280, 98.16),
            _group("unattributed", 410, 87.80),
        ],
        "requests": requests,
        "next_page": None,
        "request_totals": {
            "requests": len(requests),
            "priced": len(requests),
            "cost": str(sum(int(row["cost_pico_usd"]) for row in requests)),
            "unattributed": _pico("4.210000"),
        },
        "budget_summary": [],
        "budgets": [],
        "imports": [],
        "billing": {
            "sources": [],
            "selections": [],
            "can_manage": False,
            "approvals": False,
            "pilot": False,
        },
        "feeds": [],
        "comparison": {
            "windows": {
                "previous_start": (start - timedelta(days=options.days)).isoformat(),
                "previous_end": (start - timedelta(days=1)).isoformat(),
                "current_start": start.isoformat(),
                "current_end": end.isoformat(),
            },
            "dimension": options.dimension,
            "fingerprint": "demo",
            "total": {
                "label": None,
                "delta": "1200000000000",
                "previous": {"cost": "540000000000000", "requests": 1600, "priced": 1590, "unattributed": "20000000000000"},
                "current": {"cost": "574580000000000", "requests": 1840, "priced": 1826, "unattributed": "18760000000000"},
            },
            "groups": [],
        },
    }
    if options.view == "requests" and options.attempt:
        payload["requests"] = [row for row in requests if row["attempt_id"] == options.attempt]
    if options.view == "spend" and options.dimension != "customer":
        payload["groups"] = payload["finance"]["feature_mix"] if options.dimension == "feature" else payload["finance"]["top_models"]
    return payload


def demo_issues():
    return {"status": "ok", "scope": DEMO_SCOPE, "issues": [], "next_page": None, "demo": True}


def demo_corrections():
    return {"status": "ok", "available": True, "corrections": [], "scope": DEMO_SCOPE, "demo": True}


def demo_billing(options):
    reports = _reports(*_window(7))
    selected = next((row for row in reports if row["provider"] == options.provider
                     and row["scope_id"] == options.scope_id and row["day_utc"] == options.day.isoformat()), reports[0])
    return {
        "status": "ok",
        "demo": True,
        "scope": DEMO_SCOPE,
        "permissions": {"issue_write": False},
        "revisions": [selected],
        "selected_revision": selected,
        "next_page": None,
        "comparisons": [],
    }
