"""Household decision ranker: limits first, then weighted preferences with plain-English reasons."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from statistics import median
from typing import Any, Iterable

from .search import LISTING_FLAGS, approximate, assess, averaged_monthly_cost, effective_monthly_cost, income_restricted, listing_flags, might_fit, move_in
from .store import cheaper_than_elsewhere, duplicate_groups

WEIGHT_KEYS = ("rent", "commute", "bathrooms", "space", "evidence")

WEIGHT_PRESETS: dict[str, dict[str, int]] = {
    "balanced": {"rent": 8, "commute": 9, "bathrooms": 6, "space": 5, "evidence": 4},
    "commute": {"rent": 6, "commute": 10, "bathrooms": 4, "space": 3, "evidence": 3},
    "space": {"rent": 6, "commute": 6, "bathrooms": 9, "space": 9, "evidence": 4},
    "budget": {"rent": 10, "commute": 7, "bathrooms": 5, "space": 4, "evidence": 4},
}


# A value within this share of its limit (a commute near its cap, rent near the budget) reads as tight.
TIGHT_SHARE = 0.10

WEEKS_PER_MONTH = 52 / 12

# The cap assumed for someone who set none, and the smallest cap used as a yardstick.
DEFAULT_CAP = 40.0
MIN_CAP = 15.0

# "Clearly better" for beaten_by: enough that a person would notice it, not routing noise or a rounding of rent.
CLEAR_RENT_SHARE = 0.03
CLEAR_MINUTES = 5.0
CLEAR_SIZE_SHARE = 0.10

# price_flag: at most this share of the typical rent, this many robust deviations down, among at least this many homes.
PRICE_FLAG_SHARE = 0.60
PRICE_FLAG_DEVIATIONS = 2.5
PRICE_FLAG_SAMPLE = 8


def limit_band(value: float | None, limit: float | None) -> str | None:
    """Place a value against its limit: "under" with room to spare, "tight" within 10% of it, or "over"."""
    if value is None or limit is None or limit <= 0:
        return None
    if value > limit:
        return "over"
    if value >= limit * (1 - TIGHT_SHARE):
        return "tight"
    return "under"


def shown_minutes(value: float, limit: float | None = None) -> int:
    """Whole minutes to show. A trip past its limit rounds up, so 30.2 with a limit of 30 never reads as 30."""
    return math.ceil(value) if limit_band(value, limit) == "over" else round(value)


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


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _commute_people(commute_rank: dict[str, Any] | None) -> list[dict[str, Any]]:
    """One row per person whose trips are all timed: their average, worst leg, cap, days and score out of 100."""
    if not isinstance(commute_rank, dict):
        return []
    rows = []
    for p in commute_rank.get("people") or []:
        daily, worst = _number(p.get("daily_minutes")), _number(p.get("worst_leg_minutes"))
        if p.get("complete") is False or (daily is None and worst is None):
            continue
        one_way = daily / 2.0 if daily else worst if worst is not None else 0.0
        worst = worst if worst is not None else one_way
        listed = [_number(d.get("days_per_week")) for d in p.get("destinations") or []]
        days = sum(d for d in listed if d is not None) if any(d is not None for d in listed) else None
        weekly = _number(p.get("weekly_minutes"))
        if weekly is None and days is not None:
            weekly = one_way * 2.0 * days
        cap = max(MIN_CAP, _number(p.get("max_minutes")) or DEFAULT_CAP)
        rows.append({
            "person_id": str(p.get("person_id")),
            "one_way": round(one_way, 1),
            "worst_leg": round(worst, 1),
            "cap": _number(p.get("max_minutes")),
            "days_per_week": days,
            "score": round(0.6 * _descending(one_way, cap * 0.25, cap * 1.65) + 0.4 * _descending(worst, cap * 0.35, cap * 1.75), 1),
            "commute_hours_month": round(weekly * WEEKS_PER_MONTH / 60.0, 1) if weekly is not None else None,
        })
    return rows


def _commute_stats(commute_rank: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(commute_rank, dict) or not commute_rank.get("complete"):
        return None
    people = _commute_people(commute_rank)
    if not people:
        return None
    one_ways = [p["one_way"] for p in people]
    caps = [p["cap"] for p in people if p["cap"] is not None]
    # Someone who goes in twice a week weighs half as much as someone who goes in four times.
    weights = [1.0 if p["days_per_week"] is None else p["days_per_week"] for p in people]
    total = sum(weights)
    if total <= 0:
        weights, total = [1.0] * len(people), float(len(people))
    heaviest = max(weights)
    average = sum(p["score"] * w for p, w in zip(people, weights)) / total
    worst_off = 100.0 - max((100.0 - p["score"]) * w / heaviest for p, w in zip(people, weights))
    return {
        "avg_one_way": round(sum(m * w for m, w in zip(one_ways, weights)) / total, 1),
        "worst_leg": max(p["worst_leg"] for p in people),
        "spread": round(max(one_ways) - min(one_ways), 1),
        "reference_cap": min(caps) if caps else DEFAULT_CAP,
        "over_cap_count": int(commute_rank.get("over_cap_count") or 0),
        "over_cap_people": list(commute_rank.get("over_cap_people") or []),
        "people": people,
        # Averaging alone would let two easy trips hide a miserable one, so the worst-off person counts again.
        # Nothing here falls when somebody's trip gets shorter, which a penalty on the spread did.
        "household_score": round(0.7 * average + 0.3 * worst_off, 1),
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

    # 2. Commute component (each person against their own cap, weighted by days per week)
    cstats = _commute_stats(commute_rank)
    commute_score: float | None = None
    if cstats is not None:
        commute_score = round(_clamp(cstats["household_score"] - 20.0 * cstats["over_cap_count"]))

    timed = cstats["people"] if cstats is not None else _commute_people(commute_rank)
    hours_by_person = {p["person_id"]: p["commute_hours_month"] for p in timed}
    household_hours = (
        round(sum(hours_by_person.values()), 1)
        if cstats is not None and None not in hours_by_person.values()
        else None
    )
    hour_value = _number(search.get("value_of_time_per_hour"))
    true_cost = rent_split = None
    if hour_value is not None and household_hours is not None and eff_cost is not None:
        true_cost = round(eff_cost + household_hours * hour_value, 2)
        if len(hours_by_person) == residents:
            rent_split = fair_rent_split(eff_cost, hours_by_person, hour_value)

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
    warnings: list[str] = [LISTING_FLAGS[tag] for tag in listing_flags(listing)]

    if (averaged := averaged_monthly_cost(listing)) is not None:
        label = listing.get("concession_text") or f"{listing['concession_months']:g} mo free"
        reasons.append(f"{label}: averages {_fmt_money(averaged / residents, currency)}/person over the lease")
    if cost_per_person is not None and budget_pp is not None:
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
            legs = {str(p.get("person_id")): (_number(p.get("worst_leg_minutes")), _number(p.get("max_minutes"))) for p in commute_rank["people"]}
            over = ", ".join(
                f"{names.get(str(pid), pid)} ({shown_minutes(*legs[str(pid)])} min)"
                for pid in cstats["over_cap_people"]
            )
            warnings.append(f"Over commute cap for {over}")
    elif isinstance(commute_rank, dict):
        names = {str(p.get("id")): str(p.get("name") or p.get("id")) for p in people}
        for heading, key in (("No trip found for", "no_trip_people"), ("Over commute cap for", "over_cap_people")):
            if commute_rank.get(key):
                warnings.append(f"{heading} " + ", ".join(names.get(str(pid), str(pid)) for pid in commute_rank[key]))

    if baths is not None and residents >= 2 and float(baths) >= residents:
        reasons.append(f"{baths:g} baths for {residents} people")
    elif baths is not None and search.get("min_bathrooms") and float(baths) < float(search["min_bathrooms"]):
        warnings.append(f"Only {baths:g} baths (min {search['min_bathrooms']:g})")

    if sqft is not None and (float(sqft) / residents) >= 420:
        reasons.append(f"Spacious ({round(float(sqft) / residents)} sq ft/person)")

    if live_status == "unavailable":
        warnings.append("Live recheck flagged listing unavailable")

    unsaid = [f.replace("_", " ") for f in sieve["needs_check"] if f not in ("income_restricted", "short_stay", "per_bed")]  # Those have their own warnings above.
    if unsaid:
        pretty = ", ".join(unsaid[:4])
        warnings.append(f"Verify: {pretty}")

    # Suggested tier
    pipeline = listing.get("pipeline") or {}
    stage = pipeline.get("stage") or "found"
    explicit_tier = pipeline.get("tier") or "auto"
    if stage == "dropped" or (listing.get("annotation") or {}).get("status") == "rejected" or live_status == "unavailable":
        suggested_tier = "ruled_out"
    elif not sieve["eligible"]:
        suggested_tier = "watch" if rounded_score >= 42 else "ruled_out"
    elif not sieve["passes"]:  # Nobody should chase a home before its commute and everything else they need is known.
        suggested_tier = "watch"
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
        # Homes not everybody can rent rank after the ones anybody can, unless the search or the person says otherwise.
        "held": income_restricted(listing) and search.get("income_restricted") != "include" and explicit_tier == "auto",
        "approximate": approximate(listing),
        "eligible": sieve["eligible"],
        "passes": sieve["passes"],
        "excluded": sieve["excluded"],
        "needs_check": sieve["needs_check"],
        "available_on": move_in(listing),
        "effective_monthly_cost": eff_cost,
        "cost_per_person": cost_per_person,
        "components": components,
        "commute_stats": cstats,
        "commute_hours_month": household_hours,
        "commute_hours_by_person": hours_by_person,
        "true_monthly_cost": true_cost,
        "rent_split": rent_split,
        # These four need the rest of the search, so score_all fills them in.
        "beaten_by": None,
        "price_flag": None,
        "also_on": [],
        "group_lead": str(listing.get("id")),
        "reasons": reasons[:3],
        "warnings": warnings[:3],
    }


def fair_rent_split(rent: float, hours_by_person: dict[str, float], value_of_time_per_hour: float | None) -> dict[str, float]:
    """Split a monthly rent so that people with longer commutes pay less.

    Everyone ends up carrying the same total of rent plus their own commute time, with time priced at
    ``value_of_time_per_hour``:

        share = (rent + value x everyone's hours) / people - value x own hours

    With a rent of 3,000, time at 10 an hour and commutes of 10, 20 and 30 hours a month, the shares are
    1,100, 1,000 and 900. Nobody is ever paid to live there: a share that would go below zero is held at
    zero and the others split the rest the same way. With no value of time the split is equal. Shares are
    in whole cents and sum exactly to the rent; leftover cents go to the shortest commutes.

    It assumes equal bedrooms. It is a starting point for a conversation, not a ruling.
    """
    if not hours_by_person:
        return {}
    value = _number(value_of_time_per_hour) or 0.0
    hours = {pid: _number(h) for pid, h in hours_by_person.items()}
    if _number(rent) is None or rent < 0 or value < 0 or any(h is None or h < 0 for h in hours.values()):
        raise ValueError("fair_rent_split needs a rent, a value of time and commute hours that are zero or more")
    cents = round(rent * 100)
    paying = sorted(hours, key=lambda pid: hours[pid])
    while True:
        level = (cents + 100 * value * sum(hours[pid] for pid in paying)) / len(paying)
        if len(paying) == 1 or level - 100 * value * hours[paying[-1]] >= 0:
            break
        paying.pop()
    shares = dict.fromkeys(hours, 0)
    for pid in paying:
        shares[pid] = max(0, math.floor(level - 100 * value * hours[pid]))
    left = cents - sum(shares.values())
    for n in range(abs(left)):
        shares[paying[n % len(paying)]] += 1 if left > 0 else -1
    return {pid: share / 100 for pid, share in shares.items()}


def _short_label(listing: dict[str, Any]) -> str:
    street = str(listing.get("address") or "").split(",")[0].strip()
    unit = str(listing.get("unit") or "").strip()
    if street:
        return f"{street} {unit}" if unit and unit.lower() not in street.lower().split() else street
    title = " ".join(str(listing.get("title") or "Another listing").split())
    return title if len(title) <= 60 else title[:57].rstrip() + "..."


def _asking_rent(listing: dict[str, Any]) -> float | None:
    return _number(listing.get("rent")) or _number(listing.get("total_monthly_cost")) or None


def _flag_prices(items: list[dict[str, Any]], rows: dict[str, dict[str, Any]], leads: list[dict[str, Any]], currency: str) -> None:
    """Note rents far below the other homes with as many bedrooms in this search.

    Uses the median and the median absolute deviation of log rent, so a few fakes or penthouses cannot
    shift what counts as typical. A search with widely spread rents needs a bigger gap before it says anything.
    """
    pools: dict[float, list[float]] = {}
    for item in leads:
        row = rows[item["listing_id"]]
        beds, rent = _number(row.get("bedrooms")), _asking_rent(row)
        if beds is not None and rent:
            pools.setdefault(beds, []).append(math.log(rent))
    typical = {}
    for beds, logs in pools.items():
        if len(logs) > PRICE_FLAG_SAMPLE:
            middle = median(logs)
            typical[beds] = (middle, max(0.08, 1.4826 * median(abs(x - middle) for x in logs)), len(logs) - 1)
    for item in items:
        row = rows[item["listing_id"]]
        beds, rent = _number(row.get("bedrooms")), _asking_rent(row)
        if not rent or beds not in typical:
            continue
        middle, deviation, others = typical[beds]
        usual = math.exp(middle)
        if rent > usual * PRICE_FLAG_SHARE or (middle - math.log(rent)) / deviation < PRICE_FLAG_DEVIATIONS:
            continue
        kind = "studios" if beds == 0 else f"{beds:g}-bedroom homes"
        item["price_flag"] = {
            "short": "Far cheaper than similar apartments. See it before you send money.",
            "typical_rent": round(usual),
            "share_of_typical": round(rent / usual, 2),
            "sample": others,
            "note": (
                f"Check this price: {_fmt_money(rent, currency)} is far below the {_fmt_money(usual, currency)} typical of "
                f"{others} other {kind} in this search. It could be a bargain, one room, an old price or a scam. "
                "See it in person before you send money or documents."
            ),
        }
        item["warnings"] = ["Check this price: far below similar homes", *item["warnings"]][:3]


def _flag_cheaper_copies(items: list[dict[str, Any]], rows: dict[str, dict[str, Any]], sites: dict[str, str], currency: str) -> None:
    """Note an ad that asks far less than another site does for the same address. It says more than a typical rent, so it replaces that note."""
    by_id = {item["listing_id"]: item for item in items if not listing_flags(rows[item["listing_id"]])
             and (rows[item["listing_id"]].get("pipeline") or {}).get("live_status") != "unavailable"}
    found = cheaper_than_elsewhere([rows[ident] for ident in by_id], {rows[ident]["id"]: item["group_lead"] for ident, item in by_id.items()})
    for ident, other_id in found.items():
        row, other = rows[str(ident)], rows[str(other_id)]
        rent, elsewhere = _asking_rent(row), _asking_rent(other)
        site = sites.get(other.get("source")) or other.get("source") or "another site"
        unit = "unit" if row.get("unit") and other.get("unit") else "address"
        by_id[str(ident)]["price_flag"] = {
            "elsewhere": {"listing_id": str(other_id), "source": other.get("source"), "url": other.get("url"), "rent": elsewhere},
            "short": f"Check this: {_fmt_money(rent, currency)} here, {_fmt_money(elsewhere, currency)} on {site}",
            "note": (
                f"Check this price: this listing asks {_fmt_money(rent, currency)}, and {site} has the same {unit} at {_fmt_money(elsewhere, currency)}. "
                f"It could be an old price, one room{'' if unit == 'unit' else ', a different apartment'} or a scam. See it in person before you send money or documents."
            ),
        }
        by_id[str(ident)]["warnings"] = [f"Check this price: {_fmt_money(elsewhere, currency)} on {site}",
                                         *(w for w in by_id[str(ident)]["warnings"] if not w.startswith("Check this price"))][:3]


def _find_beaten(
    items: list[dict[str, Any]],
    rows: dict[str, dict[str, Any]],
    leads: list[dict[str, Any]],
    people: list[dict[str, Any]],
    currency: str,
) -> None:
    """Point each eligible home at another one that is no worse on anything compared and clearly better on something.

    A comparison needs both numbers, so a home with an unknown rent, commute, bedroom or bathroom count is
    never called beaten. An unknown size is left out and said so. A home that is flagged, off the market,
    placed by its area only or has more facts left to check than this one is never held up as the better choice.
    """
    names = {str(p.get("id")): str(p.get("name") or p.get("id")) for p in people}

    def facts(item: dict[str, Any]) -> dict[str, Any] | None:
        row = rows[item["listing_id"]]
        timed = {p["person_id"]: p for p in (item["commute_stats"] or {}).get("people") or []}
        if any(pid not in timed for pid in names):
            return None
        cost, beds, baths = item["effective_monthly_cost"], _number(row.get("bedrooms")), _number(row.get("bathrooms"))
        if cost is None or beds is None or baths is None or not item["eligible"]:
            return None
        trips = [timed[pid][key] for key in ("one_way", "worst_leg") for pid in names]
        return {
            "item": item,
            "lower_is_better": (cost, sum(trips), *trips, -beds, -baths),
            "sqft": _number(row.get("sqft")),
            "unknown": frozenset(item["needs_check"]),
        }

    def no_worse(a: dict[str, Any], b: dict[str, Any]) -> bool:
        for x, y in zip(a["lower_is_better"], b["lower_is_better"]):
            if x > y:
                return False
        if b["sqft"] is not None and (a["sqft"] is None or a["sqft"] < b["sqft"]):
            return False
        return a["unknown"] <= b["unknown"]

    def clear_wins(a: dict[str, Any], b: dict[str, Any]) -> list[tuple[str, str]]:
        x, y, wins = a["lower_is_better"], b["lower_is_better"], []
        if y[0] - x[0] >= CLEAR_RENT_SHARE * y[0] and y[0] > x[0]:
            wins.append(("rent", f"costs {_fmt_money(y[0] - x[0], currency)} less a month"))
        saved = [(y[2 + i] - x[2 + i], name) for i, name in enumerate(names.values())]
        saved = [(minutes, name) for minutes, name in saved if minutes >= CLEAR_MINUTES]
        if saved:
            wins.append(("commute", "saves " + " and ".join(f"{name} {round(minutes)} min" for minutes, name in saved) + " each way"))
        if y[-2] - x[-2] >= 1:
            wins.append(("bedrooms", f"has {-x[-2]:g} bedrooms instead of {-y[-2]:g}"))
        if y[-1] - x[-1] >= 0.5:
            wins.append(("bathrooms", f"has {-x[-1]:g} baths instead of {-y[-1]:g}"))
        if a["sqft"] and b["sqft"] and a["sqft"] >= b["sqft"] * (1 + CLEAR_SIZE_SHARE):
            wins.append(("sqft", f"has {round(a['sqft'] - b['sqft']):,} more sq ft"))
        return wins

    rivals = [
        fact for item in leads
        if item["tier"] != "ruled_out" and not item["price_flag"] and not item["approximate"] and (fact := facts(item)) is not None
    ]
    # Anything that beats a home is itself matched by a member of this front, so only the front needs checking.
    rivals.sort(key=lambda f: (f["lower_is_better"], -(f["sqft"] or 0), len(f["unknown"])))
    front: list[dict[str, Any]] = []
    for rival in rivals:
        if not any(no_worse(other, rival) for other in front):
            front.append(rival)
    order = {id(item): n for n, item in enumerate(items)}
    front.sort(key=lambda f: order[id(f["item"])])

    for item in items:
        mine = facts(item)
        if mine is None:
            continue
        for rival in front:
            if rival["item"]["group_lead"] == item["group_lead"] or not no_worse(rival, mine):
                continue
            wins = clear_wins(rival, mine)
            if not wins:
                continue
            said = [text for _, text in wins]
            compared = ["rent", *(["anyone's commute"] if names else []), "beds", "baths"]
            if mine["sqft"] is not None:
                compared.append("size")
            sentence = (
                f"{_short_label(rows[rival['item']['listing_id']])} "
                f"{', '.join(said[:-1]) + ' and ' + said[-1] if len(said) > 1 else said[0]}, "
                f"and is no worse on {', '.join(compared[:-1])} or {compared[-1]}."
            )
            if mine["sqft"] is None:
                sentence += " This home's size is not listed, so ask before ruling it out."
            item["beaten_by"] = {
                "listing_id": rival["item"]["listing_id"],
                "better_on": [key for key, _ in wins],
                "sentence": sentence,
            }
            break


def _group_same_homes(scored: list[dict[str, Any]], rows: dict[str, dict[str, Any]], lead: str) -> None:
    """Fill also_on and group_lead for listings of one home."""
    items = {item["listing_id"]: item for item in scored}

    def leads_by(item: dict[str, Any]) -> tuple:
        row = rows[item["listing_id"]]
        pipe = row.get("pipeline") or {}
        # A copy you have already acted on keeps leading, so a home you dropped does not return under another site's name.
        touched = (pipe.get("stage") or "found") != "found" or (row.get("annotation") or {}).get("status") not in (None, "", "none")
        cost = item["effective_monthly_cost"] if item["effective_monthly_cost"] is not None else math.inf
        evidence = -item["components"]["evidence"]
        return (
            not touched,
            pipe.get("live_status") == "unavailable",
            not item["eligible"],
            *((cost, evidence) if lead == "cheapest" else (evidence, cost)),
            item["listing_id"],
        )

    for ids in duplicate_groups(list(rows.values())):
        group = sorted((items[str(i)] for i in ids), key=leads_by)
        for item in group:
            item["group_lead"] = group[0]["listing_id"]
            item["also_on"] = [
                {
                    "listing_id": other["listing_id"],
                    "source": rows[other["listing_id"]].get("source"),
                    "url": rows[other["listing_id"]].get("url"),
                    "rent": rows[other["listing_id"]].get("rent"),
                    "effective_monthly_cost": other["effective_monthly_cost"],
                }
                for other in group if other is not item
            ]


def score_all(
    listings: Iterable[dict[str, Any]],
    config: dict[str, Any],
    commute_rankings: list[dict[str, Any]] | None = None,
    *,
    weights: dict[str, Any] | str | None = None,
    one_per_home: bool = False,
    lead: str = "evidence",
) -> list[dict[str, Any]]:
    """Score, rank and compare every listing in a search.

    Listings of the same home on several sites point at each other through ``also_on`` and share a
    ``group_lead``. ``one_per_home`` returns only the leading listing of each home, chosen by ``lead``:
    "evidence" (most facts known and freshest) or "cheapest".
    """
    if lead not in ("evidence", "cheapest"):
        raise ValueError('lead must be "evidence" or "cheapest"')
    listings = list(listings)
    rank_by_id = {str(r["listing_id"]): r for r in (commute_rankings or []) if isinstance(r, dict)}
    now_ts = datetime.now(timezone.utc).timestamp()
    scored = [
        score_listing(row, config, rank_by_id.get(str(row.get("id"))), weights=weights, now_ts=now_ts)
        for row in listings
    ]
    rows = {str(row.get("id")): row for row in listings}
    _group_same_homes(scored, rows, lead)
    if one_per_home:
        scored = [item for item in scored if item["group_lead"] == item["listing_id"]]
    currency = str(config.get("currency") or "USD").upper()
    # An income-limited rent is neither a fair comparison nor an option for everybody.
    open_leads = [item for item in scored if item["group_lead"] == item["listing_id"] and not item["held"]]
    _flag_prices([item for item in scored if not item["held"]], rows, open_leads, currency)
    sites = {source["id"]: source.get("name") for source in config.get("sources") or [] if source.get("id")}
    _flag_cheaper_copies([item for item in scored if not item["held"]], rows, sites, currency)
    for item in scored:  # A rent that needs checking is not yet a home to chase, unless the person has said so.
        if item["price_flag"] and item["suggested_tier"] in ("contact_now", "strong_next"):
            if ((rows[item["listing_id"]].get("pipeline") or {}).get("tier") or "auto") == "auto":
                item["tier"] = "watch"
            item["suggested_tier"] = "watch"
    tier_order = {"contact_now": 0, "strong_next": 1, "watch": 2, "ruled_out": 3}
    chosen = {ident for ident, row in rows.items() if ((row.get("pipeline") or {}).get("tier") or "auto") != "auto"}
    scored.sort(
        key=lambda item: (
            item["tier"] == "ruled_out",
            item["held"],
            # Homes that fit, then those that might, then those with no commute time yet, then those over a limit.
            # A tier you set yourself wins.
            0 if item["passes"] or item["listing_id"] in chosen else 1 if might_fit(item) else 2 if item["eligible"] else 3,
            # A building that names no price comes after the homes that do.
            item["listing_id"] not in chosen and might_fit(item) and item["cost_per_person"] is None,
            # An ad that gives only an area has an approximate commute, so it never outranks one with an address.
            bool(item["approximate"]) and item["listing_id"] not in chosen,
            tier_order.get(item["tier"], 2),
            not item["eligible"],
            -item["score"],
            item["cost_per_person"] if item["cost_per_person"] is not None else math.inf,
            item["listing_id"],
        )
    )
    for idx, item in enumerate(scored, start=1):
        item["rank"] = idx
    open_leads = [item for item in scored if item["group_lead"] == item["listing_id"] and not item["held"]]
    _find_beaten(scored, rows, open_leads, config.get("people") or [], currency)
    return scored


__all__ = ["TIGHT_SHARE", "WEIGHT_KEYS", "WEIGHT_PRESETS", "fair_rent_split", "limit_band", "score_all", "score_listing"]
