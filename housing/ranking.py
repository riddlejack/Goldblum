"""Household decision ranker: limits first, then weighted preferences with plain-English reasons."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Iterable

from .search import assess, effective_monthly_cost

WEIGHT_KEYS = ("rent", "commute", "bathrooms", "space", "evidence")

WEIGHT_PRESETS: dict[str, dict[str, int]] = {
    "balanced": {"rent": 8, "commute": 9, "bathrooms": 6, "space": 5, "evidence": 4},
    "commute": {"rent": 6, "commute": 10, "bathrooms": 4, "space": 3, "evidence": 3},
    "space": {"rent": 6, "commute": 6, "bathrooms": 9, "space": 9, "evidence": 4},
    "budget": {"rent": 10, "commute": 7, "bathrooms": 5, "space": 4, "evidence": 4},
}


# A value within this share of its limit (a commute near its cap, rent near the budget) reads as tight.
TIGHT_SHARE = 0.10


def limit_band(value: float | None, limit: float | None) -> str | None:
    """Place a value against its limit: "under" with room to spare, "tight" within 10% of it, or "over"."""
    if value is None or limit is None or limit <= 0:
        return None
    if value > limit:
        return "over"
    if value >= limit * (1 - TIGHT_SHARE):
        return "tight"
    return "under"


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def _descending(value: float, best: float, worst: float) -> float:
    if worst <= best:
        return 100.0 if value <= best else 0.0
    return _clamp((worst - value) / (worst - best) * 100.0)


def _ascending(value: float, worst: float, best: float) -> float:
    if best <= worst:
        return 100.0 if value >= best else 0.0
    return _clamp((value - worst) / (best - worst) * 100.0)


def _normalize_weights(raw: dict[str, Any] | str | None) -> dict[str, float]:
    if isinstance(raw, str) and raw in WEIGHT_PRESETS:
        return {k: float(v) for k, v in WEIGHT_PRESETS[raw].items()}
    base = dict(WEIGHT_PRESETS["balanced"])
    if isinstance(raw, dict):
        for key in WEIGHT_KEYS:
            val = raw.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and 0 <= val <= 10:
                base[key] = float(val)
    return {k: float(base[k]) for k in WEIGHT_KEYS}


def _currency_symbol(code: str) -> str:
    return {"USD": "$", "CAD": "C$", "AUD": "A$", "GBP": "£", "EUR": "€", "JPY": "¥"}.get(code.upper(), f"{code.upper()} ")


def _fmt_money(amount: float, currency: str) -> str:
    sym = _currency_symbol(currency)
    return f"{sym}{round(amount):,}"


def _commute_stats(commute_rank: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(commute_rank, dict) or not commute_rank.get("complete"):
        return None
    people = commute_rank.get("people") or []
    one_way_avgs: list[float] = []
    worst_legs: list[float] = []
    caps: list[float] = []
    for p in people:
        daily = p.get("daily_minutes")
        worst = p.get("worst_leg_minutes")
        if isinstance(daily, (int, float)) and daily > 0:
            one_way_avgs.append(float(daily) / 2.0)
        elif isinstance(worst, (int, float)):
            one_way_avgs.append(float(worst))
        if isinstance(worst, (int, float)):
            worst_legs.append(float(worst))
        if isinstance(p.get("max_minutes"), (int, float)):
            caps.append(float(p["max_minutes"]))
    if not one_way_avgs:
        return None
    avg_one_way = sum(one_way_avgs) / len(one_way_avgs)
    worst_leg = max(worst_legs) if worst_legs else avg_one_way
    spread = (max(one_way_avgs) - min(one_way_avgs)) if len(one_way_avgs) > 1 else 0.0
    reference_cap = min(caps) if caps else 40.0
    return {
        "avg_one_way": round(avg_one_way, 1),
        "worst_leg": round(worst_leg, 1),
        "spread": round(spread, 1),
        "reference_cap": reference_cap,
        "over_cap_count": int(commute_rank.get("over_cap_count") or 0),
        "over_cap_people": list(commute_rank.get("over_cap_people") or []),
    }


def _evidence_score(listing: dict[str, Any], now_ts: float) -> float:
    key_fields = ("rent", "bedrooms", "bathrooms", "sqft", "available_date", "address", "lat", "pets", "parking")
    known = sum(listing.get(k) is not None and listing.get(k) != "" for k in key_fields)
    completeness = (known / len(key_fields)) * 100.0
    if listing.get("synthetic"):
        freshness = 85.0
    else:
        freshness = 55.0
        obs = listing.get("observed_at")
        if isinstance(obs, str) and obs:
            try:
                dt = datetime.fromisoformat(obs.replace("Z", "+00:00"))
                age_days = max(0.0, (now_ts - dt.timestamp()) / 86400.0)
                freshness = _descending(age_days, 0.0, 45.0)
            except ValueError:
                pass
    live = (listing.get("pipeline") or {}).get("live_status")
    live_bonus = 100.0 if live == "active" else 20.0 if live == "unavailable" else 70.0
    return round(completeness * 0.55 + freshness * 0.30 + live_bonus * 0.15)


def score_listing(
    listing: dict[str, Any],
    config: dict[str, Any],
    commute_rank: dict[str, Any] | None = None,
    *,
    weights: dict[str, Any] | str | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Score one listing against the household brief and return components + plain-English reasons."""
    search = config.get("search") or {}
    people = config.get("people") or []
    currency = str(config.get("currency") or "USD").upper()
    residents = int(search.get("residents") or len(people) or 1)
    effective_weights = _normalize_weights(weights if weights is not None else config.get("weights"))
    ts = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()

    sieve = assess(listing, search, commute_rank)
    eff_cost = effective_monthly_cost(listing)
    cost_per_person = round(eff_cost / residents, 2) if eff_cost is not None else None
    budget_pp = search.get("budget_per_person")
    if budget_pp is None and search.get("max_rent") is not None:
        budget_pp = float(search["max_rent"]) / residents

    # 1. Rent component (dynamic scale anchored to household budget)
    rent_score: float | None = None
    if cost_per_person is not None:
        if budget_pp is not None and budget_pp > 0:
            # 28% below budget earns 100; 35% above budget earns 0; at budget earns ~56
            rent_score = round(_descending(cost_per_person, budget_pp * 0.72, budget_pp * 1.35))
        else:
            rent_score = round(_descending(cost_per_person, 800.0, 2400.0))

    # 2. Commute component (average, worst leg, roommate fairness spread)
    cstats = _commute_stats(commute_rank)
    commute_score: float | None = None
    if cstats is not None:
        cap = max(15.0, cstats["reference_cap"])
        avg_part = _descending(cstats["avg_one_way"], cap * 0.25, cap * 1.65)
        worst_part = _descending(cstats["worst_leg"], cap * 0.35, cap * 1.75)
        spread_part = _descending(cstats["spread"], 0.0, max(24.0, cap * 0.75))
        raw_commute = avg_part * 0.50 + worst_part * 0.35 + spread_part * 0.15
        if cstats["over_cap_count"] > 0:
            raw_commute = max(0.0, raw_commute - 20.0 * cstats["over_cap_count"])
        commute_score = round(_clamp(raw_commute))

    # 3. Bathrooms component (privacy per resident)
    baths = listing.get("bathrooms")
    baths_score: float | None = None
    if isinstance(baths, (int, float)) and not isinstance(baths, bool):
        target_baths = float(search.get("min_bathrooms") or max(1.0, residents * 0.75))
        ideal_baths = max(target_baths, float(residents))
        baths_score = round(_ascending(float(baths), max(0.5, target_baths * 0.5), ideal_baths))

    # 4. Space component (sqft per person)
    sqft = listing.get("sqft")
    space_score: float | None = None
    if isinstance(sqft, (int, float)) and not isinstance(sqft, bool):
        sqft_pp = float(sqft) / residents
        min_sqft_pp = (float(search["min_sqft"]) / residents) if search.get("min_sqft") else 250.0
        space_score = round(_ascending(sqft_pp, max(150.0, min_sqft_pp * 0.75), max(500.0, min_sqft_pp * 1.5)))

    # 5. Evidence coverage & freshness
    ev_score = _evidence_score(listing, ts)

    components: dict[str, float | None] = {
        "rent": rent_score,
        "commute": commute_score,
        "bathrooms": baths_score,
        "space": space_score,
        "evidence": ev_score,
    }

    total_w = sum(effective_weights.values())
    known_w = sum(effective_weights[k] for k in WEIGHT_KEYS if components[k] is not None)
    if total_w <= 0:
        final_score = 0.0
        coverage = 1.0
    else:
        known_avg = (
            sum(components[k] * effective_weights[k] for k in WEIGHT_KEYS if components[k] is not None) / known_w
            if known_w > 0
            else 0.0
        )
        coverage = known_w / total_w
        # Unknowns get a neutral 45 instead of 0 so sparse cards neither falsely win nor get buried.
        final_score = known_avg * coverage + 45.0 * (1.0 - coverage)

    # Hard-limit exclusions penalize score clearly while keeping listing inspectable.
    if not sieve["eligible"]:
        final_score = max(0.0, final_score - 22.0 * len(sieve["excluded"]))
    live_status = (listing.get("pipeline") or {}).get("live_status")
    if live_status == "unavailable":
        final_score = max(0.0, final_score - 40.0)

    rounded_score = round(_clamp(final_score))
    coverage_pct = round(coverage * 100)

    # Plain-English reasons & warnings
    reasons: list[str] = []
    warnings: list[str] = []

    if listing.get("concession_months") and eff_cost is not None and listing.get("rent"):
        label = listing.get("concession_text") or f"{listing['concession_months']:g} mo free"
        reasons.append(f"{label} lowers effective rent to {_fmt_money(cost_per_person, currency)}/person")
    elif cost_per_person is not None and budget_pp is not None:
        diff = budget_pp - cost_per_person
        if diff >= 50:
            reasons.append(f"{_fmt_money(diff, currency)}/person under budget")
        elif diff < 0:
            warnings.append(f"{_fmt_money(-diff, currency)}/person over budget")

    if cstats is not None:
        if cstats["over_cap_count"] == 0:
            if len(people) > 1:
                reasons.append(f"All {len(people)} within commute cap (worst {round(cstats['worst_leg'])} min)")
            else:
                reasons.append(f"Within commute cap ({round(cstats['worst_leg'])} min worst leg)")
        else:
            names = {str(p.get("id")): str(p.get("name") or p.get("id")) for p in people}
            over = ", ".join(names.get(pid, pid) for pid in cstats["over_cap_people"])
            warnings.append(f"Over commute cap for {over} ({round(cstats['worst_leg'])} min)")

    if baths is not None and residents >= 2 and float(baths) >= residents:
        reasons.append(f"{baths:g} baths for {residents} people")
    elif baths is not None and search.get("min_bathrooms") and float(baths) < float(search["min_bathrooms"]):
        warnings.append(f"Only {baths:g} baths (min {search['min_bathrooms']:g})")

    if sqft is not None and (float(sqft) / residents) >= 420:
        reasons.append(f"Spacious ({round(float(sqft) / residents)} sq ft/person)")

    if live_status == "unavailable":
        warnings.append("Live recheck flagged listing unavailable")

    if sieve["needs_check"]:
        pretty = ", ".join(f.replace("_", " ") for f in sieve["needs_check"][:4])
        warnings.append(f"Verify: {pretty}")

    # Suggested tier
    pipeline = listing.get("pipeline") or {}
    stage = pipeline.get("stage") or "found"
    explicit_tier = pipeline.get("tier") or "auto"
    if stage == "dropped" or (listing.get("annotation") or {}).get("status") == "rejected" or live_status == "unavailable":
        suggested_tier = "ruled_out"
    elif not sieve["eligible"]:
        suggested_tier = "watch" if rounded_score >= 42 else "ruled_out"
    elif rounded_score >= 76 and (cstats is None or cstats["over_cap_count"] == 0):
        suggested_tier = "contact_now"
    elif rounded_score >= 62:
        suggested_tier = "strong_next"
    else:
        suggested_tier = "watch"

    tier = suggested_tier if explicit_tier == "auto" else explicit_tier

    return {
        "listing_id": str(listing.get("id")),
        "score": rounded_score,
        "coverage": coverage_pct,
        "tier": tier,
        "suggested_tier": suggested_tier,
        "eligible": sieve["eligible"],
        "excluded": sieve["excluded"],
        "needs_check": sieve["needs_check"],
        "effective_monthly_cost": eff_cost,
        "cost_per_person": cost_per_person,
        "components": components,
        "commute_stats": cstats,
        "reasons": reasons[:3],
        "warnings": warnings[:3],
    }


def score_all(
    listings: Iterable[dict[str, Any]],
    config: dict[str, Any],
    commute_rankings: list[dict[str, Any]] | None = None,
    *,
    weights: dict[str, Any] | str | None = None,
) -> list[dict[str, Any]]:
    rank_by_id = {str(r["listing_id"]): r for r in (commute_rankings or []) if isinstance(r, dict)}
    now_ts = datetime.now(timezone.utc).timestamp()
    scored = [
        score_listing(row, config, rank_by_id.get(str(row.get("id"))), weights=weights, now_ts=now_ts)
        for row in listings
    ]
    tier_order = {"contact_now": 0, "strong_next": 1, "watch": 2, "ruled_out": 3}
    scored.sort(
        key=lambda item: (
            tier_order.get(item["tier"], 2),
            not item["eligible"],
            -item["score"],
            item["cost_per_person"] if item["cost_per_person"] is not None else math.inf,
            item["listing_id"],
        )
    )
    for idx, item in enumerate(scored, start=1):
        item["rank"] = idx
    return scored


__all__ = ["TIGHT_SHARE", "WEIGHT_KEYS", "WEIGHT_PRESETS", "limit_band", "score_all", "score_listing"]
