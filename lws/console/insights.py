"""Rule-based spend insights for the Finance console (no ML, thresholds + aggregates)."""

from decimal import Decimal
from urllib.parse import urlencode

UNATTRIBUTED_SHARE = Decimal("0.15")
CACHE_INPUT_SHARE = Decimal("0.45")
CACHE_READ_SHARE = Decimal("0.05")
RUN_SPIKE_SHARE = Decimal("0.20")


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


def build_insights(finance):
    """Ranked insight cards from a finance_snapshot payload."""
    health = finance.get("health") or {}
    use_cases = finance.get("use_case_mix") or []
    runs = finance.get("top_runs") or []
    feature_models = finance.get("feature_models") or []
    total = _usd(health.get("priced_usd"))
    cards = []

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
    return cards[:6]
