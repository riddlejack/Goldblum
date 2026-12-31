"""Sites that hand out their whole city as data, and how each result list is split so none is cut off.

``start_urls`` gives the first result pages for a search and ``more_urls`` what to read after each one. A list that is
longer than the site will show is split by price until every piece fits, so the end of a list is never lost.
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping
from urllib.parse import urljoin

from . import collectors as base

ZUMPER_DEEPEST = 4_000  # Zumper answers with nothing somewhere past its 4,900th result.
ZUMPER_SIZES = ("studios", "1-beds", "2-beds", "3-beds", "4-beds", "5-beds")  # The last two mean "or more".
DOMU_FULL = 300  # One Domu answer holds at most this many homes, whatever limit is asked for.
CRAIGSLIST_FULL = 40  # Longer lists quietly leave ads out, well before the page looks full.
TOP_RENT = 1_000_000


def _zumper_lists(html: str) -> dict[str, Any]:
    found = re.search(r"window\.__PRELOADED_STATE__\s*=\s*", html)
    try:
        state = json.JSONDecoder().raw_decode(html, found.end())[0] if found else {}
        lists = state["currentSearch"]["listables"]
    except (ValueError, KeyError, TypeError):
        return {}
    return lists if isinstance(lists, dict) and isinstance(lists.get("listables"), list) else {}


def parse_zumper(html: str, base_url: str, source: str, observed_at: str) -> list[dict]:
    """One row per home, or per building and size when Zumper shows a building as one card."""
    lists = _zumper_lists(html)
    rows, seen = [], set()
    for item in [*(lists.get("featured") or []), *(lists.get("listables") or [])]:
        if not isinstance(item, dict) or not item.get("listing_id") or item.get("listing_status") not in (1, None):
            continue
        low, high = item.get("min_bedrooms"), item.get("max_bedrooms")
        building = bool(item.get("building_id")) and (item.get("floorplan_count") or 1) > 1
        name = f"b{item['building_id']}" if building else str(item["listing_id"])
        provider_id = f"{name}-{low}bed" if building else name
        if provider_id in seen or building and low != high:
            continue  # A building of several sizes is read once per size, from that size's own list.
        seen.add(provider_id)
        address, unit = base._extract_unit(base._as_text(item.get("address")))
        town = ", ".join(filter(None, (item.get("city"), f"{item.get('state') or ''} {item.get('zipcode') or ''}".strip())))
        # Zumper fills an unknown size with the largest number it can store.
        smallest, largest = (size if size and size < 50_000 else None for size in (item.get("min_square_feet"), item.get("max_square_feet")))
        baths = item.get("min_bathrooms")
        halves = item.get("min_all_bathrooms") or []
        if isinstance(baths, (int, float)) and len(halves) == 2 and halves[1]:
            baths += 0.5 * halves[1]
        listed = f"{address}, {town}" if address and town else address
        row = base._listing(
            source=source, provider_id=provider_id, url=urljoin(base_url, str(item.get("url") or "")),
            title=base._as_text(item.get("building_name")) or base._as_text(item.get("title")),
            address=listed, unit=unit, grain="floorplan" if building else "unit",
            rent=item.get("min_price") or None, bedrooms=low, bathrooms=baths,
            sqft=smallest if smallest == largest or not building else None,
            available_date=str(item.get("date_available") or "")[:10] or None,
            parking=True if any("parking" in str(tag).lower() for tag in item.get("building_amenity_tags") or []) else None,
            amenities=[str(tag) for tag in [*(item.get("amenity_tags") or []), *(item.get("building_amenity_tags") or [])]] or None,
            property_type="apartment", observed_at=observed_at,
            notes=f"Lowest price for this size; {item['floorplan_count']} floor plans in the building" if building else None,
        )
        row["lat"], row["lon"] = item.get("lat") or None, item.get("lng") or None
        row["photos"] = [f"https://img.zumpercdn.com/{number}/1280x960" for number in item.get("image_ids") or []]
        row["photo_url"] = next(iter(row["photos"]), None)
        rows.append(row)
    return rows


def _domu_homes(payload: str) -> list[dict]:
    try:
        markers = json.loads(payload).get("markers") or []
    except (ValueError, AttributeError):
        return []
    return [marker["rent"] for marker in markers if isinstance(marker, dict) and isinstance(marker.get("rent"), dict)]


def _domu_beds(text: object) -> int | float | None:
    text = str(text or "").strip()
    return 0 if re.fullmatch(r"(?i)studio|convertible", text) else base._coerce_number((re.match(r"\d+(?:\.\d+)?", text) or [None])[0])


def parse_domu(payload: str, base_url: str, source: str, observed_at: str) -> list[dict]:
    """Domu's map answer: single homes, and buildings with a starting price for the smallest size that was asked for."""
    rows = []
    for item in _domu_homes(payload):
        if not item.get("nid") or item.get("status") != "published" or str(item.get("room_for_rent") or "").lower() in ("yes", "1"):
            continue
        building = item.get("type") == "building"
        beds = _domu_beds(item.get("bedroom") if building else item.get("bedroom_formatted"))
        address, unit = base._extract_unit(base._as_text(item.get("title" if building else "address")))
        # Towers advertise a size, not a home: "#2/1.5" is two beds and one and a half baths.
        size_only = None if building else re.search(r"(?i)\s*#\s*(?:\d(?:\.\d)?/\d(?:\.\d)?|studio|convertible)\b[^,]*", address or "")
        if size_only:
            address, unit = address.replace(size_only[0], ""), None
        town = re.search(r",\s*([^,]+,\s*[A-Z]{2}(?:\s+\d{5})?)\s*$", str(item.get("address") or ""))
        if town and address and town.group(1) not in address:
            address = f"{address}, {town.group(1)}"
        pets, parking = str(item.get("features_amenities_pets") or ""), str(item.get("features_amenities_parking") or "")
        row = base._listing(
            source=source, provider_id=f"{item['nid']}-{beds}bed" if building else str(item["nid"]),
            url=urljoin(base_url, f"/node/{item['nid']}"), title=base._as_text(item.get("title")),
            address=address, unit=None if building else unit, grain="floorplan" if building or size_only else "unit",
            rent=base._money(str(item.get("price") or item.get("price_formatted") or "")), bedrooms=beds,
            bathrooms=base._coerce_number(item.get("bathroom_formatted")) if not building else None,
            sqft=(base._coerce_number(item.get("area")) or None) if not building else None,
            pets=True if "allowed" in pets.lower() and "not" not in pets.lower() else False if re.match(r"(?i)no", pets) else None,
            parking=True if parking.lower() == "yes" else False if parking.lower() == "no" else None,
            property_type="apartment", observed_at=observed_at,
            notes=f"Lowest price for this size; {item['unit_count']} homes open in the building" if building and item.get("unit_count") else None,
        )
        row["lat"], row["lon"] = base._coerce_number(item.get("address_lat")), base._coerce_number(item.get("address_lng"))
        row["photos"] = [link.split("?")[0] for link in str(item.get("carousel_images") or item.get("media_image") or "").split(",") if link.startswith("https:")]
        row["photo_url"] = next(iter(row["photos"]), None)
        rows.append(row)
    return rows


def _limits(search: Mapping[str, object]) -> tuple[int, int | None]:
    from .portals import _ask_up_to, _beds
    rent = _ask_up_to(search)
    return _beds(search) or 0, round(rent) if rent else None


def _domu_url(url: str, beds: int, low: int, high: int, limit: int = DOMU_FULL) -> str:
    from .portals import _with_query
    size = {"domu_bedrooms_min": beds, "domu_bedrooms_max": beds} if beds else {}
    return _with_query(urljoin(url, "/find/map/markers"), {"page": 0, "limit": limit, **size,
                                                           "domu_rentalprice_min": low, "domu_rentalprice_max": high})


def start_urls(adapter: str, url: str, search: Mapping[str, object], whole_city: bool = False, city_page: str | None = None) -> list[str]:
    """The first page of every piece this search is read in, or nothing for a site read as one list."""
    from .portals import search_url
    beds, rent = _limits({} if whole_city else search)
    if adapter == "zumper":
        ends = f"/price-0,{rent}" if rent else ""
        return [f"{url.rstrip('/')}/{size}{ends}" for size in ZUMPER_SIZES[min(beds, len(ZUMPER_SIZES) - 1):]]
    if adapter == "domu":
        # Studios have no size filter of their own, so with no size asked for the first list holds every home. The
        # others then only add each building's price per size, and their smaller limit marks them as not to be split.
        return [_domu_url(url, size, 0, rent or TOP_RENT, DOMU_FULL if size == beds or beds else 100) for size in range(beds, 7)]
    if whole_city and adapter == "rentable":
        base_page = url.split("?")[0].rstrip("/")
        return [base_page, f"{base_page}/studio-apartments-for-rent", f"{base_page}/1-bedroom-apartments-for-rent"]
    if whole_city and adapter == "affordablehousing":
        base_page = url.split("?")[0].rstrip("/")
        return [f"{base_page}/", f"{base_page}/1-bed/"]
    if whole_city and adapter == "craigslist":
        from .portals import _with_query
        # A circle and the site's own idea of the city each hold homes the other leaves out. Unfiltered last, for ads with no price.
        views = [search_url(adapter, page, {}) for page in (url, city_page) if page]
        return [_with_query(view, {"min_price": 0, "max_price": TOP_RENT}) for view in views] + views
    return []


def _halves(low: int, high: int, rents: list[float]) -> list[tuple[int, int]]:
    """Two price ranges that share a list between them, or nothing when one price is all there is."""
    inside = sorted(int(rent) for rent in rents if rent and low <= rent <= high)
    if low >= high:
        return []
    middle = inside[len(inside) // 2] if inside else (low + high) // 2
    middle = min(max(middle, low), high - 1)
    return [(low, middle), (middle + 1, high)]


def more_urls(adapter: str, payload: str, page_url: str, rows: list[dict]) -> tuple[list[str], bool] | None:
    """What to read after one page, and whether anything had to be given up. None for a site this module does not split."""
    from .portals import _query, _with_query
    if adapter == "zumper":
        lists = _zumper_lists(payload)
        count, query = int(lists.get("matching") or 0), _query(page_url)
        path = page_url.split("?")[0]
        if query.get("page"):
            return [], False  # The first page already asked for all the others.
        if count > ZUMPER_DEEPEST:
            band = re.search(r"/price-(\d+),(\d+)$", path)
            low, high = (int(band[1]), int(band[2])) if band else (0, TOP_RENT)
            halves = _halves(low, high, [row["rent"] for row in rows])
            if halves:
                stem = path[:band.start()] if band else path
                return [f"{stem}/price-{a},{b}" for a, b in halves], False
        shown = len(lists.get("listables") or []) or 25  # 25 or 50 a page, as Zumper likes.
        pages = -(-min(count, ZUMPER_DEEPEST) // shown)
        return [f"{path}?page={page}" for page in range(2, pages + 1)], count > ZUMPER_DEEPEST
    if adapter == "domu":
        query = _query(page_url)
        homes = [home for home in _domu_homes(payload) if home.get("type") != "building"]
        if len(homes) < DOMU_FULL or query.get("limit") != str(DOMU_FULL):
            return [], False
        rents = [base._money(str(home.get("price") or "")) for home in homes]
        halves = _halves(int(query["domu_rentalprice_min"]), int(query["domu_rentalprice_max"]), rents)
        beds = int(query.get("domu_bedrooms_min") or 0)
        return [_domu_url(page_url, beds, a, b) for a, b in halves], not halves
    if adapter == "craigslist":
        query = _query(page_url)
        if len(rows) < CRAIGSLIST_FULL or "max_price" not in query:
            return [], False
        halves = _halves(int(query.get("min_price") or 0), int(query["max_price"]), [row["rent"] for row in rows])
        if not halves and "min_bedrooms" not in query:
            return [_with_query(page_url, {"min_bedrooms": n, "max_bedrooms": n}) for n in range(9)], False
        return [_with_query(page_url, {"min_price": a, "max_price": b}) for a, b in halves], not halves
    return None


def explicit_empty(adapter: str, payload: str) -> bool:
    if adapter == "zumper":
        return _zumper_lists(payload).get("matching") == 0 or bool(_zumper_lists(payload))
    try:
        return adapter == "domu" and isinstance(json.loads(payload).get("query"), (dict, list))
    except (ValueError, AttributeError):
        return False


__all__ = ["explicit_empty", "more_urls", "parse_domu", "parse_zumper", "start_urls"]
