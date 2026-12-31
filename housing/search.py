"""Search preferences, effective rent, move-in date parsing, and hard-filter sieve."""
from __future__ import annotations

from datetime import date, datetime
import math
import re


_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def parse_available_date(raw, reference: date | None = None) -> date | None:
    """Parse common listing availability strings ('NOW', '12/15/26', 'October 1', ISO)."""
    if raw is None or not isinstance(raw, str):
        return None
    text = " ".join(raw.strip().split())
    if not text:
        return None
    today = reference or date.today()
    cleaned = re.sub(r"^(?:available|avail\.?|move[- ]in)\s*:?\s*", "", text, flags=re.I).strip()
    low = cleaned.lower()
    if low in {"now", "immediately", "immediate", "today", "asap"}:
        return today
    # ISO YYYY-MM-DD (or ISO timestamp prefix)
    iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})\b", cleaned)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return None
    # US numeric MM/DD/YYYY or MM/DD/YY
    slash = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{2,4})\b", cleaned)
    if slash:
        month, day, year = int(slash.group(1)), int(slash.group(2)), int(slash.group(3))
        if year < 100:
            year += 2000
        try:
            return date(year, month, day)
        except ValueError:
            return None
    # Month name + day (+ optional year), e.g. "October 1" or "Oct 15, 2026"
    named = re.match(r"^([A-Za-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b", cleaned)
    if named and named.group(1).lower() in _MONTHS:
        month = _MONTHS[named.group(1).lower()]
        day = int(named.group(2))
        year = int(named.group(3)) if named.group(3) else today.year
        try:
            candidate = date(year, month, day)
        except ValueError:
            return None
        # If no year was stated and the date is more than 60 days in the past, assume next year.
        if not named.group(3) and (today - candidate).days > 60:
            try:
                candidate = date(year + 1, month, day)
            except ValueError:
                pass
        return candidate
    # Day + Month name (+ optional year), e.g. "1 Oct 2026"
    dmy = re.match(r"^(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)\.?(?:,?\s+(\d{4}))?\b", cleaned)
    if dmy and dmy.group(2).lower() in _MONTHS:
        day = int(dmy.group(1))
        month = _MONTHS[dmy.group(2).lower()]
        year = int(dmy.group(3)) if dmy.group(3) else today.year
        try:
            return date(year, month, day)
        except ValueError:
            return None
    return None


def effective_monthly_cost(row: dict) -> float | None:
    """What leaves the bank each month: rent and monthly fees. Free months never lower it, so a limit holds in every month you pay."""
    base = row.get("total_monthly_cost")
    if base is None:
        rent = row.get("rent")
        if rent is None:
            return None
        fees = row.get("monthly_fees")
        base = float(rent) + (float(fees) if isinstance(fees, (int, float)) and not isinstance(fees, bool) else 0.0)
    else:
        base = float(base)
    return round(base, 2)


def averaged_monthly_cost(row: dict) -> float | None:
    """The monthly cost spread over the lease after free months, for information only. None when no month is free."""
    cost, free = effective_monthly_cost(row), row.get("concession_months")
    if cost is None or not isinstance(free, (int, float)) or isinstance(free, bool) or free <= 0:
        return None
    lease = row.get("lease_months")
    term = float(lease) if isinstance(lease, (int, float)) and not isinstance(lease, bool) and lease > free else 12.0
    return round(cost * (term - float(free)) / term, 2) if free < term else None


# Tags collectors put in a listing's amenities when the advertised price is not open to everybody.
LISTING_FLAGS = {
    "Income-restricted": "Income limits: only for renters who qualify",
    "Waiting list": "Waiting list, not open now",
    "Room in a shared home": "One room, not the whole home",
    "Furnished short stay": "Furnished short stay: ask how long, and what a longer lease costs",
    "Price may be per bed": "This may be the price of one bed: smaller apartments in the building cost far more",
}
INCOME_RESTRICTED = ("include", "flag", "exclude")


def listing_flags(row: dict) -> list[str]:
    return [tag for tag in LISTING_FLAGS if tag in (row.get("amenities") or [])]


def income_restricted(row: dict) -> bool:
    return bool({"Income-restricted", "Waiting list"} & set(listing_flags(row)))


_STREET_WORD = re.compile(
    r"\b(?:st|street|ave|avenue|rd|road|ln|lane|blvd|boulevard|dr|drive|way|ct|court|pl|place|ter|terrace|pkwy|parkway|hwy|highway|cir|circle|"
    r"trl|trail|row|close|crescent|gardens|mews|rue|via|calle|carrer|avenida|rua|laan)\b|(?:stra(?:ss|ß)e|str\.|straat|gade|gatan|vej)\b|&", re.I)


def names_a_street(address) -> bool:
    """Whether an address says where the home is, rather than only its town, area or postcode district.

    Many ads give just "Austin, TX". Looking that up returns the middle of town and a wonderful, false commute.
    """
    text = str(address or "")
    if re.search(r"\b[A-Z]{1,2}\d[A-Z\d]?\s+\d[A-Z]{2}\b", text):  # A full UK postcode covers about one street.
        return True
    text = re.sub(r"\b[A-Z]{1,2}\d{1,2}[A-Z]?\b|\b\d{5}(?:-\d{4})?\b(?!\s+[A-Za-z]+\s+(?:st|street|ave|avenue|rd|road|blvd|dr|drive|ln|lane|way|hwy|pkwy)\b)", " ", text)
    return bool(re.search(r"\d", text) or _STREET_WORD.search(text))


# Craigslist says how closely it placed an ad's pin. On four Austin ads read on December 26, 2026, the two with a street
# address said 5 and 10, and the two with only a postcode said 22 and shared one pin.
LOOSE_PIN = 20

# Why a commute is only roughly right, and what to do about it.
APPROXIMATE = {
    "unopened": "The search results don’t show a street address, so commutes are approximate. The listing may give one.",
    "no_address": "The listing gives no street address, so commutes are approximate. Ask for it.",
    "loose_pin": "The listing’s map pin is only near its address, so commutes are approximate.",
}


def approximate(row: dict) -> str | None:
    """Why a home's pin may stand for its whole area, as a key of APPROXIMATE, or None when it marks the address.

    Craigslist places every ad, so commutes from an area's shared pin look as exact as any other.
    """
    if row.get("lat") is None:
        return None
    if not names_a_street(row.get("address")):
        return "no_address" if row.get("ad_opened") else "unopened"
    return "loose_pin" if (row.get("pin_accuracy") or 0) >= LOOSE_PIN else None


def validate_search(search):
    if not isinstance(search, dict):
        raise ValueError("search must be an object")
    for key in ("residents", "budget_per_person", "min_rent", "max_rent", "min_bedrooms", "min_bathrooms", "min_sqft",
                "value_of_time_per_hour"):
        value = search.get(key)
        if value in (None, ""):
            search[key] = None
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f"search.{key} must be a nonnegative number")
        if key == "residents" and (not 1 <= value <= 20 or int(value) != value):
            raise ValueError("Use 1–20 residents")
    if not search.get("max_rent") and search.get("residents") and search.get("budget_per_person"):
        search["max_rent"] = search["residents"] * search["budget_per_person"]
    for key in ("pets_required", "parking_required"):
        if key in search and not isinstance(search[key], bool):
            raise ValueError(f"search.{key} must be true or false")
    if search.get("income_restricted") not in (None, "", *INCOME_RESTRICTED):
        raise ValueError("search.income_restricted must be include, flag or exclude")
    if search.get("move_in_date"):
        try:
            date.fromisoformat(search["move_in_date"])
        except (ValueError, TypeError):
            raise ValueError("move_in_date must be YYYY-MM-DD") from None
    return search


def move_in(row) -> str | None:
    """When a home can be moved into: "now", an ISO date, or None when the listing doesn't say."""
    raw = row.get("available_date")
    text = re.sub(r"^(?:available|avail\.?|move[- ]in)\s*:?\s*", "", str(raw or "").strip(), flags=re.I).strip().lower()
    if text in {"now", "immediately", "immediate", "today", "asap"}:
        return "now"
    day = parse_available_date(raw)
    return day.isoformat() if day else None


def assess(row, search, commute_rank: dict | None = None):
    excluded, unknown = [], []
    cost = effective_monthly_cost(row)
    lowest, highest = search.get("min_rent"), search.get("max_rent")
    if lowest is not None or highest is not None:
        if cost is None:
            unknown.append("rent")
        elif (highest is not None and cost > highest) or (lowest is not None and cost < lowest):
            excluded.append("rent")
    checks = (("bedrooms", "min_bedrooms", lambda x, y: x >= y),
              ("bathrooms", "min_bathrooms", lambda x, y: x >= y),
              ("sqft", "min_sqft", lambda x, y: x >= y))
    for field, setting, comparison in checks:
        bound = search.get(setting)
        if bound is None:
            continue
        if row.get(field) is None:
            unknown.append(field)
        elif not comparison(row[field], bound):
            excluded.append(field)
    for field, setting in (("pets", "pets_required"), ("parking", "parking_required")):
        if search.get(setting):
            if row.get(field) is None:
                unknown.append(field)
            elif not row[field]:
                excluded.append(field)
    if search.get("move_in_date"):
        available = move_in(row)
        if available is None:
            unknown.append("available_date")
        elif available != "now" and available > date.fromisoformat(search["move_in_date"]).isoformat():
            excluded.append("available_date")
    if search.get("income_restricted") == "exclude" and income_restricted(row):
        excluded.append("income_restricted")
    elif search.get("income_restricted") != "include" and income_restricted(row):
        unknown.append("income_restricted")  # Whether this household qualifies, or the list is open, is still to be asked.
    if "Furnished short stay" in listing_flags(row):
        unknown.append("short_stay")  # Its price is for one length of stay, so it can't be held against a limit for a year.
    if "Price may be per bed" in listing_flags(row):
        unknown.append("per_bed")
    if commute_rank is not None:
        # One trip known to be too long, or not to exist, rules a home out even while another person's is unknown.
        if commute_rank.get("over_cap_count", 0) > 0 or commute_rank.get("no_trip_people"):
            excluded.append("commute")
        elif not commute_rank.get("complete"):
            unknown.append("commute")
    # Eligible means nothing rules it out. It passes only when the ad also answers every limit and every commute is timed.
    # A missing move-in date alone doesn't hold a home back: most sites leave it off their result pages.
    return {"eligible": not excluded, "passes": not excluded and not set(unknown) - {"available_date"},
            "excluded": excluded, "needs_check": unknown}


def might_fit(verdict: dict) -> bool:
    """Every commute is within its limit, but the ad leaves out something else that a limit needs."""
    return bool(verdict["eligible"]) and not verdict["passes"] and "commute" not in verdict["needs_check"]


def summarize(rows, search, rankings: list[dict] | None = None):
    rank_by_id = {str(r["listing_id"]): r for r in (rankings or []) if isinstance(r, dict)}
    values = [assess(row, search, rank_by_id.get(str(row.get("id")))) for row in rows]
    # Step-by-step sieve breakdown (total -> budget -> beds/baths/size -> commute caps)
    after_budget = 0
    after_size = 0
    after_commute = 0
    for v in values:
        ex = set(v["excluded"])
        if "rent" not in ex:
            after_budget += 1
            if not ({"bedrooms", "bathrooms", "sqft", "pets", "parking", "available_date", "income_restricted"} & ex):
                after_size += 1
                if v["passes"]:
                    after_commute += 1
    return {
        "total": len(rows),
        "matching": sum(v["passes"] for v in values),
        "to_check": sum(might_fit(v) for v in values),
        "untimed": sum(v["eligible"] and "commute" in v["needs_check"] for v in values),
        "needs_check": sum(v["eligible"] and bool(v["needs_check"]) for v in values),
        "excluded": sum(not v["eligible"] for v in values),
        "sieve": {
            "total": len(rows),
            "after_budget": after_budget,
            "after_specs": after_size,
            "after_commute": after_commute,
        },
    }
