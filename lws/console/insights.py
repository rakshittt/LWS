"""Rule-based spend insights for the Finance console (no ML, thresholds + aggregates)."""

from decimal import Decimal
from urllib.parse import urlencode

UNATTRIBUTED_SHARE = Decimal("0.15")
CACHE_INPUT_SHARE = Decimal("0.45")
CACHE_READ_SHARE = Decimal("0.05")
RUN_SPIKE_SHARE = Decimal("0.20")
PATH_SHARE = Decimal("0.20")
USE_CASE_SHARE = Decimal("0.25")
MODEL_SHARE = Decimal("0.30")
FEATURE_MODEL_SHARE = Decimal("0.20")
UNIT_COST_RATIO = Decimal("2")
UNIT_COST_MIN_CALLS = 3


def _usd(value):
    if value is None:
        return Decimal(0)
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _share(part, whole):
    whole = _usd(whole)
    if whole <= 0:
        return Decimal(0)
    return _usd(part) / whole


def _pct(share):
    return f"{(share * 100):.0f}%"


def _money(value):
    return f"{_usd(value).quantize(Decimal('0.01'))} USD"


def _use_case_label(label):
    return {
        "text_generation": "text generation",
        "voice_call": "voice / audio",
        "image_generation": "image generation",
        "video_generation": "video generation",
        "embedding": "embeddings",
        "other": "other calls",
    }.get(label, label or "recorded calls")


def build_insights(finance):
    """Ranked insight cards from a finance_snapshot payload."""
    health = finance.get("health") or {}
    use_cases = finance.get("use_case_mix") or []
    runs = finance.get("top_runs") or []
    feature_models = finance.get("feature_models") or []
    api_paths = finance.get("api_paths") or []
    model_use_cases = finance.get("model_use_cases") or []
    models = finance.get("top_models") or []
    total = _usd(health.get("priced_usd"))
    priced_calls = int(health.get("priced") or 0)
    cards = []

    if api_paths and total > 0:
        top = api_paths[0]
        share = _share(top.get("amount_usd"), total)
        if share >= PATH_SHARE and top.get("endpoint"):
            avg = top.get("avg_usd_per_priced_call")
            cards.append({
                "id": "costliest_api_path",
                "severity": 96,
                "title": f"{top['endpoint']} on {top.get('model') or 'an unrecorded model'} is the costliest API path",
                "detail": (
                    f"{_pct(share)} of priced $ ({_money(top.get('amount_usd'))}) comes from "
                    f"{top.get('requests') or 0:,} calls to {top['endpoint']} using "
                    f"{top.get('model') or 'an unrecorded model'} for {_use_case_label(top.get('modality'))}. "
                    f"Average priced call: {_money(avg) if avg is not None else 'unavailable'}."
                ),
                "action": "Open these calls",
                "href": "?" + urlencode(dict(view="requests", endpoint=top["endpoint"], model=top.get("model") or "")),
            })

    if use_cases and total > 0:
        top_case = max(use_cases, key=lambda row: _usd(row.get("amount_usd")))
        case_share = _share(top_case.get("amount_usd"), total)
        if case_share >= USE_CASE_SHARE and top_case.get("label"):
            in_case = [row for row in model_use_cases if row.get("modality") == top_case["label"]]
            dominant = max(in_case, key=lambda row: _usd(row.get("amount_usd"))) if in_case else None
            model_note = ""
            if dominant and _usd(top_case.get("amount_usd")) > 0:
                model_note = (
                    f" {dominant.get('model') or 'An unrecorded model'} accounts for "
                    f"{_pct(_share(dominant.get('amount_usd'), top_case.get('amount_usd')))} of that use case "
                    f"({_money(dominant.get('amount_usd'))})."
                )
            cards.append({
                "id": f"use_case_{top_case['label']}",
                "severity": 86,
                "title": f"{_use_case_label(top_case['label']).capitalize()} is the main product use case",
                "detail": (
                    f"{_pct(case_share)} of priced $ ({_money(top_case.get('amount_usd'))}) is "
                    f"{_use_case_label(top_case['label'])}.{model_note}"
                ),
                "action": "Open use-case Calls",
                "href": "?" + urlencode(dict(view="requests", modality=top_case["label"])),
                "modality": top_case["label"],
            })

    if models and total > 0:
        top_model = max(models, key=lambda row: _usd(row.get("amount_usd")))
        model_share = _share(top_model.get("amount_usd"), total)
        if model_share >= MODEL_SHARE and top_model.get("label"):
            used_for = sorted({
                _use_case_label(row.get("modality"))
                for row in model_use_cases if row.get("model") == top_model["label"]
            })
            endpoints = [
                row.get("endpoint") for row in api_paths
                if row.get("model") == top_model["label"] and row.get("endpoint")
            ][:3]
            where = []
            if used_for:
                where.append("used for " + ", ".join(used_for))
            if endpoints:
                where.append("on " + ", ".join(endpoints))
            cards.append({
                "id": "model_concentration",
                "severity": 84,
                "title": f"{top_model['label']} accounts for most model spend",
                "detail": (
                    f"{_pct(model_share)} of priced $ ({_money(top_model.get('amount_usd'))}) ran on "
                    f"{top_model['label']}"
                    + (f", {'; '.join(where)}." if where else ".")
                ),
                "action": "Open model Calls",
                "href": "?" + urlencode(dict(view="requests", model=top_model["label"])),
            })

    window_avg = (total / priced_calls) if priced_calls else Decimal(0)
    if window_avg > 0:
        expensive = [
            row for row in api_paths
            if (row.get("priced") or 0) >= UNIT_COST_MIN_CALLS
            and _usd(row.get("avg_usd_per_priced_call")) >= window_avg * UNIT_COST_RATIO
        ]
        if expensive:
            top = max(expensive, key=lambda row: _usd(row.get("avg_usd_per_priced_call")))
            cards.append({
                "id": "high_unit_cost",
                "severity": 82,
                "title": f"{top.get('model') or 'A model'} on {top.get('endpoint') or 'an endpoint'} costs more per call",
                "detail": (
                    f"{(top.get('priced') or 0):,} priced calls to {top.get('endpoint')} using "
                    f"{top.get('model') or 'an unrecorded model'} average "
                    f"{_money(top.get('avg_usd_per_priced_call'))} each, against "
                    f"{_money(window_avg)} for the window."
                ),
                "action": "Inspect these calls",
                "href": "?" + urlencode(dict(
                    view="requests", endpoint=top.get("endpoint") or "", model=top.get("model") or "",
                )),
            })

    tagged_models = [
        row for row in feature_models
        if row.get("feature") and row["feature"] != "unattributed" and row.get("model")
        and _share(row.get("amount_usd"), total) >= FEATURE_MODEL_SHARE
    ]
    if tagged_models and total > 0:
        top = max(tagged_models, key=lambda row: _usd(row.get("amount_usd")))
        cards.append({
            "id": "feature_model_spend",
            "severity": 80,
            "title": f"{top['feature']} spends heavily on {top['model']}",
            "detail": (
                f"{_pct(_share(top.get('amount_usd'), total))} of priced $ "
                f"({_money(top.get('amount_usd'))}) is {top['feature']} on {top['provider']} "
                f"{top['model']} across {top.get('calls') or 0:,} calls."
            ),
            "action": "Open feature Calls",
            "href": "?" + urlencode(dict(
                view="requests", provider=top["provider"], feature=top["feature"], model=top["model"],
            )),
        })

    unattributed_customer = _usd(health.get("unattributed_customer_usd"))
    customer_share = _share(unattributed_customer, total)
    if total > 0 and customer_share >= UNATTRIBUTED_SHARE:
        cards.append({
            "id": "tag_customers",
            "severity": 98,
            "title": "Tag unattributed customer spend",
            "detail": (
                f"{_pct(customer_share)} of priced spend ({_money(unattributed_customer)}) "
                "has customer=unattributed. Send X-Gw-Customer so Finance can assign owners."
            ),
            "action": "Open attribution guide",
            "href": "/docs#attribution",
        })


    multimodal = [
        row for row in use_cases
        if row.get("label") in {"voice_call", "image_generation", "video_generation"}
        and _usd(row.get("amount_usd")) > 0
    ]
    if multimodal and total > 0:
        top = max(multimodal, key=lambda row: _usd(row.get("amount_usd")))
        share = _share(top.get("amount_usd"), total)
        if share >= Decimal("0.10"):
            labels = {
                "voice_call": "voice / realtime calls",
                "image_generation": "image generation",
                "video_generation": "video generation",
            }
            cards.append({
                "id": f"modality_{top['label']}",
                "severity": 88,
                "title": f"Review {labels[top['label']]} spend",
                "detail": (
                    f"{_pct(share)} of priced $ is {labels[top['label']]} "
                    f"({_usd(top.get('amount_usd')).quantize(Decimal('0.01'))} USD). "
                    "Compare model rates and caps for that modality separately from text chat."
                ),
                "action": "Open modality Calls",
                "href": f"?view=requests&modality={top['label']}",
                "modality": top["label"],
            })

    unattributed = _usd(health.get("unattributed_feature_usd"))
    unattributed_share = _share(unattributed, total)
    if total > 0 and unattributed_share >= UNATTRIBUTED_SHARE:
        cards.append({
            "id": "tag_features",
            "severity": 100,
            "title": "Tag unattributed product surfaces",
            "detail": (
                f"{_pct(unattributed_share)} of priced spend ({unattributed.quantize(Decimal('0.01'))} USD) "
                "has feature=unattributed. Send X-Gw-Feature (and X-Gw-Customer) so Finance can assign owners."
            ),
            "action": "Open attribution guide",
            "href": "/docs#attribution",
        })

    # A low cache hit ratio alone cannot establish that inputs are reusable.
    for row in feature_models:
        feature, model = row.get("feature"), row.get("model")
        if not feature or feature == "unattributed" or not model or not row.get("complete"):
            continue
        inputs = _usd(row["inputs"])
        cached = _usd(row["cached"])
        if (row["calls"] < 2 or not inputs or _usd(row["amount_usd"]) <= 0
                or _share(inputs, inputs + _usd(row["outputs"])) < CACHE_INPUT_SHARE
                or _share(cached, inputs) >= CACHE_READ_SHARE):
            continue
        cards.append({
            "id": "inspect_cache",
            "severity": 90,
            "title": f"Check prefix reuse for {feature} on {model}",
            "detail": (
                f"{row['calls']:,} priced calls on {row['provider']} reported {cached:,} "
                f"cached reads out of {inputs:,} input tokens. Check locally for reusable prefixes. "
                "If eligible, have the feature owner test caching on comparable work and "
                "measure cost, quality and latency."
            ),
            "action": "Inspect these calls",
            "href": "?" + urlencode(dict(view="requests", provider=row["provider"], feature=feature, model=model)),
            "feature": feature, "model": model,
        })
        break

    for run in runs[:3]:
        run_usd = _usd(run.get("amount_usd"))
        if total <= 0 or run.get("label") in (None, "unattributed"):
            continue
        if _share(run_usd, total) >= RUN_SPIKE_SHARE:
            cards.append({
                "id": f"budget_run_{run['label']}",
                "severity": 75,
                "title": "Budget a heavy agent run",
                "detail": (
                    f"Run `{run['label']}` is {_pct(_share(run_usd, total))} of priced $ "
                    f"({run_usd.quantize(Decimal('0.01'))} USD). Cap that path with an X-Gw-Run-Id budget."
                ),
                "action": "Open run Calls",
                "href": "?" + urlencode(dict(view="requests", run_id=run["label"])),
                "run_id": run["label"],
            })
            break

    cards.sort(key=lambda card: (-card["severity"], card["id"]))
    return cards[:8]
