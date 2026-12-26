"""Explain the spend delta with exact fractions before rounding to pico-USD."""

from fractions import Fraction

from psycopg import sql


def explain(rows, total):
    # Attribute growth at old unit cost first, then mix, then quantities at
    # prior rates, then price changes. Corrections are a separate bridge.
    if len(rows) > 2000 or not rows:
        return None
    periods = ({}, {})
    for row in rows:
        if row["incomplete"]:
            return None
        key = (row["provider"], row["feature"], row["model"], row["tier"], row["long_context"])
        periods[int(row["recent"])][key] = row
    old, new = periods
    if not old or not new:
        return None
    for period, label in ((old,"previous"), (new,"current")):
        if sum(row["calls"] for row in period.values()) != total[label]["requests"]:
            return None
    growth = Fraction(total["current"]["requests"],total["previous"]["requests"])
    effects = dict.fromkeys(("volume","model_and_feature_mix","usage","cache","unit_prices","historical_corrections"), Fraction())
    for key in sorted(set(old) | set(new), key=str):
        a, b = old.get(key), new.get(key)
        if a:
            effects["volume"] += (growth - 1) * int(a["original"])
            effects["historical_corrections"] -= int(a["adjustment"])
        if b:
            effects["historical_corrections"] += int(b["adjustment"])
        if not a or not b:
            effects["model_and_feature_mix"] += int(b["original"]) if b else -growth * int(a["original"])
            continue
        mix = Fraction(b["calls"], a["calls"])
        effects["model_and_feature_mix"] += (mix - growth) * int(a["original"])
        for name in a["components"].keys() | b["components"].keys():
            t0, c0 = a["components"].get(name, (0,0))
            t1, c1 = b["components"].get(name, (0,0))
            if not (t0 or t1):
                continue
            rate = Fraction(c0,t0) if t0 else Fraction(c1,t1)
            effects["cache" if name.startswith("cache_") else "usage"] += rate * (t1 - mix*t0)
            effects["unit_prices"] += c1 - t1*rate
    if sum(effects.values()) != int(total["delta"]):
        return None
    rounded = {key: round(value) for key,value in effects.items()}
    residual = int(total["delta"]) - sum(rounded.values())
    if residual:
        rounded["rounding"] = residual
    return {key:str(value) for key,value in rounded.items()}


def spend_drivers(cursor, where, args, windows, total):
    if any(total[k]["requests"] != total[k]["priced"] or not total[k]["requests"]
           for k in ("previous","current")):
        return None
    rows = cursor.execute(sql.SQL("""
        WITH selected AS MATERIALIZED (
            SELECT start_day_utc >= %s AS recent, provider,feature,served_model AS model,
                   service_tier AS tier,original_evidence->>'long_context' AS long_context,
                   original_pico_usd, cost_pico_usd, original_evidence,usage
            FROM accounting_requests WHERE {where} AND (start_day_utc<=%s OR start_day_utc>=%s)
        ), cohorts AS (
            SELECT recent,provider,feature,model,tier,long_context,count(*) AS calls,
                sum(original_pico_usd) AS original, sum(cost_pico_usd-original_pico_usd) AS adjustment,
                bool_or(original_evidence IS NULL OR usage IS NULL OR model IS NULL OR tier IS NULL) AS incomplete
            FROM selected GROUP BY 1,2,3,4,5,6
        ), parts AS (
            SELECT recent,provider,feature,model,tier,long_context,line->>'component' AS component,
                   sum((line->>'tokens')::numeric) AS tokens, sum((line->>'cost_pico_usd')::numeric) AS amount
            FROM selected CROSS JOIN LATERAL jsonb_array_elements(original_evidence->'charges') AS line
            GROUP BY 1,2,3,4,5,6,7
        ), charges AS (
            SELECT recent,provider,feature,model,tier,long_context,
                   jsonb_object_agg(component,jsonb_build_array(tokens,amount)) AS components
            FROM parts GROUP BY 1,2,3,4,5,6
        )
        SELECT c.*,coalesce(charges.components,'{{}}'::jsonb) AS components FROM cohorts c
        LEFT JOIN charges USING (recent,provider,feature,model,tier,long_context) LIMIT 2001
    """).format(where=where), (windows.current_start,*args,windows.previous_end,windows.current_start)).fetchall()
    return explain(rows,total)
