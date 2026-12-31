"""Bounded collectors for public rental result pages and normalized feeds.

Adapters keep facts at the result-card grain.  Collection checks robots.txt,
stays on one site, honors per-source page/listing/request bounds, and never
logs in, solves challenges, or follows listing detail pages.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import importlib
import json
import re
import time
from typing import Any, Callable, Iterable, Mapping
from urllib import error, request
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit
import zlib

from . import __version__
from .adverts import join_notes as _join_notes, mark_room_ad as _mark_room_ad, tag as _tag, unknown_rents

USER_AGENT = f"goldblum/{__version__} (local personal-use collector)"
MAX_PAGE_BYTES = 12 * 1024 * 1024
MAX_PAGES = 60
MAX_LISTINGS = 5_000
MAX_REQUESTS = 80
CITY_LIMITS = (3_000, 100_000, 6_000)  # Pages, homes and requests for one site when a whole city is read.
MAX_FAILURES = 3
MAX_CRAWL_DELAY = 10.0
PAGE_DELAY = 1.0
MAX_REDIRECTS = 3
_sleep = time.sleep
PARSABLE_ADAPTERS = ("appfolio", "managebuilding", "showmojo", "craigslist", "sabbaticalhomes", "json",
                     "apartmentlist", "rentable", "affordablehousing", "rightmove", "kijiji", "zumper", "domu")
SUPPORTED_ADAPTERS = PARSABLE_ADAPTERS + ("homeharvest", "assisted")
PARSER_VERSIONS = {
    "appfolio": "appfolio-html-v2",
    "managebuilding": "managebuilding-html-v2",
    "showmojo": "showmojo-gallery-html-v1",
    "craigslist": "craigslist-static-html-v2",
    "sabbaticalhomes": "sabbaticalhomes-city-html-v1",
    "json": "json-feed-v2",
    "homeharvest": "homeharvest-v1",
    "apartmentlist": "apartmentlist-flight-v1",
    "rentable": "rentable-html-v1",
    "affordablehousing": "affordablehousing-html-v1",
    "rightmove": "rightmove-json-v1",
    "kijiji": "kijiji-json-v1",
    "zumper": "zumper-state-v1",
    "domu": "domu-map-v1",
}


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["_Node | str"] = field(default_factory=list)
    parent: "_Node | None" = None


class _TreeParser(HTMLParser):
    """A minimal HTML tree sufficient for the two server-rendered card shapes."""

    _VOID = {
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("document")
        self._stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        node = _Node(
            tag,
            {name.lower(): value or "" for name, value in attrs},
            parent=self._stack[-1],
        )
        self._stack[-1].children.append(node)
        if tag not in self._VOID:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in self._VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self._stack[-1].children.append(data)


def _clean(value: str) -> str:
    return " ".join(value.split())


def _text(node: _Node | None) -> str:
    if node is None:
        return ""
    chunks: list[str] = []

    def visit(item: _Node | str) -> None:
        if isinstance(item, str):
            chunks.append(item)
        else:
            for child in item.children:
                visit(child)

    visit(node)
    return _clean(" ".join(chunks))


def _nodes(root: _Node, predicate: Callable[[_Node], bool]) -> Iterable[_Node]:
    for child in root.children:
        if not isinstance(child, _Node):
            continue
        if predicate(child):
            yield child
        yield from _nodes(child, predicate)


def _classes(node: _Node) -> set[str]:
    return set(node.attrs.get("class", "").split())


def _has_class(name: str) -> Callable[[_Node], bool]:
    return lambda node: name in _classes(node)


def _first(root: _Node, predicate: Callable[[_Node], bool]) -> _Node | None:
    return next(iter(_nodes(root, predicate)), None)


def _document(html: str | bytes) -> _Node:
    if isinstance(html, bytes):
        html = html.decode("utf-8", errors="replace")
    parser = _TreeParser()
    parser.feed(html)
    parser.close()
    return parser.root


def _canonical_url(base_url: str, href: str) -> str:
    parts = urlsplit(urljoin(base_url, href))
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))


def _number(value: str | None) -> int | float | None:
    if value is None:
        return None
    value = value.strip()
    if not re.fullmatch(r"\d+(?:\.\d+)?", value):
        return None
    parsed = float(value)
    return int(parsed) if parsed.is_integer() else parsed


def _money(value: str) -> int | float | None:
    # A range, deposit, or other multi-number string is not a single monthly rent.
    amounts = re.findall(r"(?:[CA]\$|[$£€])\s*([0-9][0-9,]*(?:\.\d{1,2})?)", value)
    if len(amounts) != 1:
        return None
    parsed = float(amounts[0].replace(",", ""))
    if parsed <= 0:
        return None
    return int(parsed) if parsed.is_integer() else parsed


def _parse_pets_flag(value: object) -> tuple[bool | None, str | None]:
    """Parse pets policy into strict bool|None plus optional descriptive note."""
    if value is None or value == "":
        return None, None
    if isinstance(value, bool):
        return value, None
    text = _as_text(value)
    if not text:
        return None, None
    low = text.lower()
    if low in {"true", "yes", "1"}:
        return True, None
    if low in {"false", "no", "0", "none", "no pets", "not allowed", "no pets allowed", "not pet friendly"}:
        return False, None
    if re.search(r"\b(?:no\s+pets?|pets?\s+not\s+allowed|no\s+dogs?\s*(?:or|/|&)\s*cats?|not\s+pet[- ]friendly)\b", low):
        return False, None
    if re.search(r"\b(?:pet[- ]friendly|pets?\s+(?:allowed|ok|okay|welcome|negotiable|accepted)|(?:cats?|dogs?)\s+(?:ok|okay|allowed|welcome|friendly))\b", low):
        return True, None
    return None, f"Pets mentioned: {text[:120]}"


def _parse_parking_flag(value: object) -> tuple[bool | None, str | None]:
    """Parse parking availability into strict bool|None plus optional descriptive note."""
    if value is None or value == "":
        return None, None
    if isinstance(value, bool):
        return value, None
    text = _as_text(value)
    if not text:
        return None, None
    low = text.lower()
    if low in {"true", "yes", "1"}:
        return True, None
    if low in {"false", "no", "0", "none", "no parking", "not available"}:
        return False, None
    if re.search(r"\b(?:no\s+(?:on[- ]?site\s+)?parking|parking\s+not\s+available)\b", low):
        return False, None
    if re.search(r"\b(?:garage|parking\s+(?:included|available|space|spot|on[- ]?site)|off[- ]?street\s+parking|assigned\s+parking|carport|driveway|one\s+space|\d+\s+spaces?)\b", low):
        return True, None
    return None, f"Parking mentioned: {text[:120]}"


def _extract_unit(address: str | None) -> tuple[str | None, str | None]:
    """Extract an explicit unit token (Apt 4, Unit 2B, #301) without guessing street numbers."""
    if not address:
        return address, None
    match = re.search(r"(?:,\s*|\s+)(?:(?:apt|unit|ste|suite)(?:\.\s*|\s+#?\s*|(?=\d))|#\s*)([A-Za-z0-9][A-Za-z0-9-]{0,12})\b", address, re.I)
    if not match:
        return address, None
    return address, match.group(1).strip()


_WORD_NUMS = {"one": 1.0, "two": 2.0, "three": 3.0, "half": 0.5}


def _extract_concession(text: str) -> tuple[float | None, str | None]:
    """Detect advertised free-month concessions like '2 months free' or '1 month free'."""
    if not text:
        return None, None
    match = re.search(
        r"\b((?:\d+(?:\.\d+)?)|one|two|three|half)\s+months?\s+free\b",
        text,
        re.I,
    )
    if not match:
        return None, None
    raw_num = match.group(1).lower()
    months = _WORD_NUMS.get(raw_num)
    if months is None:
        try:
            months = float(raw_num)
        except ValueError:
            return None, None
    if not 0 < months <= 6:
        return None, None
    return months, _clean(match.group(0))


def _bed_bath(value: str) -> tuple[int | float | None, int | float | None]:
    studio = bool(re.search(r"\bstudio\b", value, re.I))
    bed_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:bd|bed(?:room)?s?)\b", value, re.I)
    bath_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:ba|bath(?:room)?s?)\b", value, re.I)
    beds = 0 if studio else _number(bed_match.group(1) if bed_match else None)
    baths = _number(bath_match.group(1) if bath_match else None)
    return beds, baths


def _square_feet(value: str) -> int | float | None:
    match = re.search(r"([0-9][0-9,]*(?:\.\d+)?)\s*(?:sq\.?\s*ft\.?|square\s+feet)\b", value, re.I)
    return _number(match.group(1).replace(",", "") if match else None)


def _string_list(value: object, field_name: str) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        items = re.split(r"\s*[|;,]\s*", value)
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        raise ValueError(f"JSON listing {field_name} must be a string, array, or null")
    result = []
    for item in items:
        if not isinstance(item, (str, int, float)) or isinstance(item, bool):
            raise ValueError(f"JSON listing {field_name} values must be scalar")
        cleaned = _clean(str(item))
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result or None


def _as_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (str, int, float)):
        return _clean(str(value)) or None
    if isinstance(value, Mapping):
        parts = [f"{key}: {_as_text(item)}" for key, item in value.items() if _as_text(item)]
        return "; ".join(parts) or None
    if isinstance(value, (list, tuple, set)):
        parts = [_as_text(item) for item in value]
        return "; ".join(item for item in parts if item) or None
    return _clean(str(value)) or None


def _listing(
    *,
    source: str,
    provider_id: str,
    url: str | None,
    title: str | None,
    address: str | None,
    unit: str | None,
    grain: str,
    rent: int | float | None,
    bedrooms: int | float | None,
    bathrooms: int | float | None,
    observed_at: str,
    sqft: int | float | None = None,
    available_date: str | None = None,
    property_type: str | None = None,
    amenities: list[str] | None = None,
    pets: bool | None = None,
    parking: bool | None = None,
    notes: str | None = None,
    total_monthly_cost: int | float | None = None,
    concession_months: float | None = None,
    concession_text: str | None = None,
    photo_url: str | None = None,
) -> dict:
    row = {
        "id": f"{source}:{provider_id}",
        "source": source,
        "source_id": provider_id,
        "url": url,
        "title": title or None,
        "address": address or None,
        "unit": unit,
        "grain": grain,
        "rent": rent,
        "bedrooms": bedrooms,
        "bathrooms": bathrooms,
        "sqft": sqft,
        "available_date": available_date or None,
        "property_type": property_type or None,
        "amenities": amenities,
        "pets": pets,
        "parking": parking,
        "lat": None,
        "lon": None,
        "observed_at": observed_at,
        "historical": False,
        "photo_url": photo_url or None,
    }
    if notes:
        row["notes"] = notes
    if total_monthly_cost is not None:
        row["total_monthly_cost"] = total_monthly_cost
    if concession_months is not None:
        row["concession_months"] = concession_months
    if concession_text:
        row["concession_text"] = concession_text
    unknown_rents(row)
    return row


def _parse_appfolio(root: _Node, base_url: str, source: str, observed_at: str) -> list[dict]:
    rows: list[dict] = []
    seen: set[str] = set()
    for card in _nodes(root, _has_class("listing-item")):
        detail = _first(
            card,
            lambda node: node.tag == "a"
            and re.search(r"/listings/detail/[^/?#]+", node.attrs.get("href", ""), re.I) is not None,
        )
        if detail is None:
            continue
        match = re.search(r"/listings/detail/([^/?#]+)", detail.attrs["href"], re.I)
        if not match:
            continue
        provider_id = unquote(match.group(1))
        if provider_id in seen:
            continue
        seen.add(provider_id)

        facts: dict[str, str] = {}
        for term in _nodes(card, lambda node: node.tag == "dt"):
            if term.parent is None:
                continue
            siblings = term.parent.children
            try:
                term_index = siblings.index(term)
            except ValueError:
                continue
            value_node = next(
                (item for item in siblings[term_index + 1 :] if isinstance(item, _Node) and item.tag == "dd"),
                None,
            )
            if value_node is not None:
                facts[_text(term).upper()] = _text(value_node)

        title_node = _first(card, _has_class("listing-item__title"))
        title_link = _first(title_node, lambda node: node.tag == "a") if title_node else None
        title = _text(title_link or title_node)
        address = _text(_first(card, _has_class("js-listing-address")))
        if not address:
            image = _first(card, lambda node: node.tag == "img" and bool(node.attrs.get("alt")))
            address = _clean(image.attrs.get("alt", "")) if image else ""

        bed_text = facts.get("BED / BATH", "")
        bedrooms, bathrooms = _bed_bath(bed_text)
        # ``rent`` is base monthly rent. Mandatory fees may be included in the
        # provider's separate total, so the two values must never be substituted.
        rent = _money(facts.get("RENT", ""))
        total_monthly_cost = _money(facts.get("TOTAL MONTHLY PRICE", ""))
        available = facts.get("AVAILABLE", "")
        sqft_text = next(
            (value for key, value in facts.items() if key in {"SQUARE FEET", "SQ FT", "SQ. FT.", "SIZE"}),
            "",
        )
        sqft = _square_feet(sqft_text) or _number(sqft_text.replace(",", ""))
        notes = f"Availability reported by source: {available}" if available else None
        if total_monthly_cost is not None and rent is None:
            notes = _join_notes(notes, "Base rent not reported; total monthly cost retained separately")
        concession_months, concession_text = _extract_concession(_text(card))

        # The card's picture is loaded late, from an address of its own that also holds a larger copy.
        picture = _first(card, lambda node: node.tag == "img" and "images.cdn.appfolio.com/" in node.attrs.get("data-original", ""))
        photo = re.sub(r"/medium(\.\w+)$", r"/large\1", picture.attrs["data-original"]) if picture else None

        rows.append(
            _listing(
                source=source,
                provider_id=provider_id,
                photo_url=photo,
                url=_canonical_url(base_url, detail.attrs["href"]),
                title=title,
                address=address,
                unit=None,
                grain="unit",
                rent=rent,
                bedrooms=bedrooms,
                bathrooms=bathrooms,
                sqft=sqft,
                available_date=available or None,
                observed_at=observed_at,
                notes=notes,
                total_monthly_cost=total_monthly_cost,
                concession_months=concession_months,
                concession_text=concession_text,
            )
        )
    return rows


def _json_scalar(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"JSON listing {field_name} must be a string or null")
    return value.strip() or None


def _json_number(value: object, field_name: str) -> int | float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"JSON listing {field_name} must be a number or null")
    parsed = float(value)
    if not (-float("inf") < parsed < float("inf")):
        raise ValueError(f"JSON listing {field_name} must be finite")
    if field_name not in ("lat", "lon") and parsed < 0:
        raise ValueError(f"JSON listing {field_name} cannot be negative")
    return int(parsed) if parsed.is_integer() else parsed


def _parse_json(payload: str | bytes, base_url: str, source: str, observed_at: str) -> list[dict]:
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8", errors="strict")
    document = json.loads(payload)
    records = document.get("listings") if isinstance(document, dict) else document
    if not isinstance(records, list):
        raise ValueError('JSON feed must be an array or an object with a "listings" array')

    rows: list[dict] = []
    seen: set[str] = set()
    valid_grains = {"unit", "floorplan", "property", "unknown"}
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError(f"JSON listing at index {index} must be an object")
        raw_provider_id = record.get("source_id") or record.get("id")
        provider_id = str(raw_provider_id).strip() if raw_provider_id is not None else ""
        if not provider_id:
            raise ValueError(f"JSON listing at index {index} needs source_id or id")
        if provider_id in seen:
            raise ValueError(f"duplicate JSON source_id: {provider_id}")
        seen.add(provider_id)

        grain = record.get("grain") or "unknown"
        if grain not in valid_grains:
            raise ValueError(f"invalid JSON listing grain: {grain!r}")
        raw_url = _json_scalar(record.get("url"), "url")
        exact_url = _canonical_url(base_url, raw_url) if raw_url else None
        if exact_url and urlsplit(exact_url).scheme not in ("http", "https"):
            raise ValueError("JSON listing URL must use HTTP(S)")
        lat = _json_number(record.get("lat"), "lat")
        lon = _json_number(record.get("lon"), "lon")
        if (lat is None) != (lon is None):
            raise ValueError("JSON listing must provide both lat and lon or neither")
        if lat is not None and not -90 <= lat <= 90:
            raise ValueError("JSON listing latitude is out of range")
        if lon is not None and not -180 <= lon <= 180:
            raise ValueError("JSON listing longitude is out of range")
        historical = record.get("historical", False)
        if not isinstance(historical, bool):
            raise ValueError("JSON listing historical must be boolean")

        pets_flag, pets_note = _parse_pets_flag(record.get("pets"))
        parking_flag, parking_note = _parse_parking_flag(record.get("parking"))
        row = _listing(
            source=source,
            provider_id=provider_id,
            url=exact_url,
            title=_json_scalar(record.get("title"), "title"),
            address=_json_scalar(record.get("address"), "address"),
            unit=_json_scalar(record.get("unit"), "unit"),
            grain=grain,
            rent=_json_number(record.get("rent"), "rent"),
            bedrooms=_json_number(record.get("bedrooms"), "bedrooms"),
            bathrooms=_json_number(record.get("bathrooms"), "bathrooms"),
            sqft=_json_number(record.get("sqft"), "sqft"),
            available_date=_json_scalar(record.get("available_date"), "available_date"),
            property_type=_json_scalar(record.get("property_type"), "property_type"),
            amenities=_string_list(record.get("amenities"), "amenities"),
            pets=pets_flag,
            parking=parking_flag,
            observed_at=observed_at,
            notes=_join_notes(_json_scalar(record.get("notes"), "notes"), pets_note, parking_note),
            total_monthly_cost=_json_number(record.get("total_monthly_cost"), "total_monthly_cost"),
            concession_months=_json_number(record.get("concession_months"), "concession_months"),
            concession_text=_json_scalar(record.get("concession_text"), "concession_text"),
        )
        row["lat"] = lat
        row["lon"] = lon
        row["historical"] = historical
        rows.append(row)
    return rows


def _split_managebuilding_title(title: str, locality: str) -> tuple[str, str | None]:
    if " - " in title:
        street, unit = title.rsplit(" - ", 1)
        if street.strip() and unit.strip():
            return _clean(", ".join(part for part in (street, locality) if part)), _clean(unit)
    return _clean(", ".join(part for part in (title, locality) if part)), None


def _parse_managebuilding(root: _Node, base_url: str, source: str, observed_at: str) -> list[dict]:
    rows: list[dict] = []
    seen: set[str] = set()
    for card in _nodes(
        root,
        lambda node: node.tag == "a"
        and "featured-listing" in _classes(node)
        and re.search(r"/resident/public/rentals/[^/?#]+", node.attrs.get("href", ""), re.I) is not None,
    ):
        match = re.search(r"/resident/public/rentals/([^/?#]+)", card.attrs["href"], re.I)
        if not match:
            continue
        provider_id = unquote(match.group(1))
        if provider_id in seen:
            continue
        seen.add(provider_id)

        title = _text(_first(card, _has_class("featured-listing__title")))
        locality = _text(_first(card, _has_class("featured-listing__address")))
        address, unit = _split_managebuilding_title(title, locality)
        feature_text = _text(_first(card, _has_class("featured-listing__features")))
        text_beds, text_baths = _bed_bath(feature_text)
        bedrooms = _number(card.attrs.get("data-bedrooms"))
        bathrooms = _number(card.attrs.get("data-bathrooms"))
        if bedrooms is None:
            bedrooms = text_beds
        if bathrooms is None:
            bathrooms = text_baths
        rent = _number(card.attrs.get("data-rent"))
        if rent is None or rent <= 0:
            rent = _money(_text(_first(card, _has_class("featured-listing__price"))))
        property_type = card.attrs.get("data-type", "")
        grain = "unit" if unit else ("property" if property_type.lower() == "singlefamily" else "unknown")
        available = _text(_first(card, _has_class("featured-listing__availability")))
        notes = f"Availability reported by source: {available}" if available else None
        sqft = _number(card.attrs.get("data-square-feet")) or _square_feet(feature_text)
        if sqft is not None and sqft <= 0:
            sqft = None

        rows.append(
            _listing(
                source=source,
                provider_id=provider_id,
                url=_canonical_url(base_url, card.attrs["href"]),
                title=title,
                address=address,
                unit=unit,
                grain=grain,
                rent=rent,
                bedrooms=bedrooms,
                bathrooms=bathrooms,
                sqft=sqft,
                available_date=available or None,
                property_type=property_type or None,
                observed_at=observed_at,
                notes=notes,
            )
        )
    return rows


def _parse_showmojo(root: _Node, base_url: str, source: str, observed_at: str) -> list[dict]:
    rows: list[dict] = []
    seen: set[str] = set()
    for card in _nodes(root, lambda node: node.tag == "div" and "js-listing" in _classes(node)):
        provider_id = card.attrs.get("id", "")
        if provider_id.startswith("uid_"):
            provider_id = provider_id[4:]
        link = _first(card, lambda node: node.tag == "a" and re.search(r"/l/[a-z0-9]+/", node.attrs.get("href", ""), re.I) is not None)
        if not provider_id and link:
            match = re.search(r"/l/([a-z0-9]+)/", link.attrs["href"], re.I)
            provider_id = match.group(1) if match else ""
        if not provider_id or provider_id in seen:
            continue
        seen.add(provider_id)
        street_unit = _text(_first(card, _has_class("listing-address-header")))
        locality = _text(_first(card, _has_class("listing-city-state-zip")))
        address, unit = _split_managebuilding_title(street_unit, locality)
        text = _text(card)
        bedrooms = bathrooms = sqft = None
        for icon in _nodes(card, _has_class("listing-icon-wrap")):
            image = _first(icon, lambda node: node.tag == "img")
            icon_name = image.attrs.get("src", "").lower() if image else ""
            value = _coerce_number(_text(icon))
            if "bed-" in icon_name and bedrooms is None:
                bedrooms = value
            elif "bath-" in icon_name and bathrooms is None:
                bathrooms = value
            elif ("square" in icon_name or "ruler" in icon_name) and sqft is None:
                sqft = value
        rent_info = _text(_first(card, _has_class("rent-info")))
        available = None
        available_match = re.search(r"Available\s+(.+?)(?:\s+[·|]|$)", rent_info, re.I)
        if available_match:
            available = _clean(available_match.group(1))
        property_type = None
        for candidate in ("Apartment", "House", "Condo", "Townhouse", "Duplex"):
            if re.search(rf"\b{candidate}\b", rent_info, re.I):
                property_type = candidate.lower()
                break
        pets_flag, pets_note = _parse_pets_flag(text) if re.search(r"\b(?:pets?|cats?|dogs?)\b", text, re.I) else (None, None)
        parking_flag, parking_note = _parse_parking_flag(text) if re.search(r"\b(?:parking|garage|carport)\b", text, re.I) else (None, None)
        concession_months, concession_text = _extract_concession(text)
        if not unit:
            _, unit = _extract_unit(street_unit)
        row = _listing(
            source=source,
            provider_id=provider_id,
            url=_canonical_url(base_url, link.attrs["href"]) if link else base_url,
            title=_text(_first(card, _has_class("listing-title"))),
            address=address,
            unit=unit,
            grain="unit" if unit else "property",
            rent=_money(_text(_first(card, _has_class("price"))) or rent_info),
            bedrooms=bedrooms,
            bathrooms=bathrooms,
            sqft=sqft or _square_feet(text),
            available_date=available,
            property_type=property_type,
            pets=pets_flag,
            parking=parking_flag,
            observed_at=observed_at,
            notes=_join_notes(pets_note, parking_note),
            concession_months=concession_months,
            concession_text=concession_text,
        )
        lat = _coerce_number(card.attrs.get("data-lat"))
        lon = _coerce_number(card.attrs.get("data-long") or card.attrs.get("data-lng"))
        if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 and not (lat == 0 and lon == 0):
            row["lat"] = lat
            row["lon"] = lon
        rows.append(row)
    return rows


def _coerce_number(value: object) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        match = re.search(r"-?\d+(?:\.\d+)?", value.replace(",", ""))
        if not match:
            return None
        parsed = float(match.group())
    else:
        return None
    return int(parsed) if parsed.is_integer() else parsed


def _jsonld_items(root: _Node) -> list[dict[str, Any]]:
    documents: list[dict[str, Any]] = []
    for script in _nodes(
        root,
        lambda node: node.tag == "script" and node.attrs.get("type", "").lower() == "application/ld+json",
    ):
        try:
            value = json.loads(_text(script))
        except (json.JSONDecodeError, TypeError):
            continue
        values = value if isinstance(value, list) else [value]
        for item in values:
            if not isinstance(item, dict):
                continue
            graph = item.get("@graph")
            if isinstance(graph, list):
                documents.extend(child for child in graph if isinstance(child, dict))
            else:
                documents.append(item)
    return documents


def _parse_craigslist(root: _Node, base_url: str, source: str, observed_at: str) -> list[dict]:
    """Parse Craigslist's public static search cards; no detail requests."""

    schema_items: list[dict[str, Any]] = []
    for document in _jsonld_items(root):
        candidates = document.get("itemListElement")
        if isinstance(candidates, list):
            for candidate in candidates:
                if isinstance(candidate, dict):
                    item = candidate.get("item", candidate)
                    if isinstance(item, dict):
                        schema_items.append(item)

    rows: list[dict] = []
    seen: set[str] = set()
    cards = list(_nodes(root, lambda node: node.tag == "li" and "cl-static-search-result" in _classes(node)))
    by_name: dict[str, list[dict[str, Any]]] = {}
    for item in schema_items:
        by_name.setdefault(_clean(str(item.get("name") or "")), []).append(item)
    for index, card in enumerate(cards):
        link = _first(card, lambda node: node.tag == "a" and bool(node.attrs.get("href")))
        if link is None:
            continue
        exact_url = _canonical_url(base_url, link.attrs["href"])
        id_match = re.search(r"/(?:(\d+)(?:\.html)?|view/d/[^/]+/([A-Za-z0-9]{10,}))/?$", urlsplit(exact_url).path)
        provider_id = (id_match.group(1) or id_match.group(2)) if id_match else hashlib.sha256(exact_url.encode()).hexdigest()[:20]
        if provider_id in seen:
            continue
        seen.add(provider_id)
        title = card.attrs.get("title") or _text(_first(card, _has_class("title")))
        # Cards and structured data are separate lists. Join them by position only
        # when the names agree, so one posting never gets another's coordinates.
        schema = schema_items[index] if index < len(schema_items) else {}
        if not schema or schema.get("name") and _clean(str(schema["name"])) != _clean(title):
            named = by_name.get(_clean(title), [])
            schema = named[0] if len(named) == 1 else {}
        address_value = schema.get("address")
        if isinstance(address_value, Mapping):
            address = _clean(", ".join(
                str(address_value.get(key, ""))
                for key in ("streetAddress", "addressLocality", "addressRegion", "postalCode")
                if address_value.get(key)
            ))
        else:
            address = _as_text(address_value)
        text = _text(card)
        text_beds, text_baths = _bed_bath(text)
        bedrooms = _coerce_number(schema.get("numberOfBedrooms"))
        bathrooms = _coerce_number(schema.get("numberOfBathroomsTotal"))
        bedrooms = text_beds if bedrooms is None else bedrooms
        # The structured count is a whole number, so a 2.5-bath home is listed as 3.
        if bathrooms is None or text_baths and bathrooms - 1 < text_baths < bathrooms:
            bathrooms = text_baths
        rent = _money(_text(_first(card, _has_class("price"))) or text)
        price_note = None
        if rent is not None and rent < 100:
            price_note, rent = f"Placeholder price in the posting: {rent}", None
        geo = schema.get("geo") if isinstance(schema.get("geo"), Mapping) else schema
        location = _text(_first(card, _has_class("location")))
        location_note = f"Search-card location: {location}" if location and location != address else None
        pets_flag, pets_note = _parse_pets_flag(text) if re.search(r"\b(?:cats?|dogs?|pets?)\b", text, re.I) else (None, None)
        parking_flag, parking_note = _parse_parking_flag(text) if re.search(r"\b(?:parking|garage)\b", text, re.I) else (None, None)
        concession_months, concession_text = _extract_concession(text)
        row = _listing(
            source=source,
            provider_id=provider_id,
            url=exact_url,
            title=title,
            address=address,
            unit=None,
            grain="unknown",
            rent=rent,
            bedrooms=bedrooms,
            bathrooms=bathrooms,
            sqft=_square_feet(text),
            property_type=_as_text(schema.get("@type")),
            pets=pets_flag,
            parking=parking_flag,
            observed_at=observed_at,
            notes=_join_notes(location_note, price_note, pets_note, parking_note),
            concession_months=concession_months,
            concession_text=concession_text,
        )
        lat = _coerce_number(geo.get("latitude")) if isinstance(geo, Mapping) else None
        lon = _coerce_number(geo.get("longitude")) if isinstance(geo, Mapping) else None
        if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 and not (lat == 0 and lon == 0):
            row["lat"] = lat
            row["lon"] = lon
        rows.append(row)
    return rows


def _parse_sabbaticalhomes(root: _Node, base_url: str, source: str, observed_at: str) -> list[dict]:
    """Parse the site's single-page city carousel without fetching details."""

    rows: list[dict] = []
    seen: set[str] = set()
    for card in _nodes(root, lambda node: "listing-card" in _classes(node)):
        link = _first(card, lambda node: node.tag == "a" and re.search(r"/rental/\d+", node.attrs.get("href", "")) is not None)
        if link is None:
            continue
        match = re.search(r"/rental/(\d+)", link.attrs["href"])
        if not match or match.group(1) in seen:
            continue
        provider_id = match.group(1)
        seen.add(provider_id)
        text = _text(card)
        bedrooms, bathrooms = _bed_bath(text)
        rate = re.search(r"From\s+(?:[A-Z]{3}\s+)?\$([0-9,]+(?:\.\d+)?)\s*/\s*(\w+)", text, re.I)
        rent = None
        notes = None
        if rate:
            if rate.group(2).lower().startswith("month"):
                rent = _number(rate.group(1).replace(",", ""))
            else:
                notes = f"Non-monthly advertised rate retained as text: {rate.group(0)}"
        available = ""
        available_match = re.search(r"Available\s+(.+?)(?:From\s+(?:[A-Z]{3}\s+)?\$|View Description|$)", text, re.I)
        if available_match:
            available = _clean(available_match.group(1))
        title_node = _first(card, lambda node: bool(node.attrs.get("data-listing-title")))
        title = title_node.attrs.get("data-listing-title", "") if title_node else ""
        if not title:
            title = _text(_first(card, _has_class("listing-card-title")))
        pets_flag, pets_note = _parse_pets_flag(text) if re.search(r"\bpets?\b", text, re.I) else (None, None)
        parking_flag, parking_note = _parse_parking_flag(text) if re.search(r"\b(?:parking|garage)\b", text, re.I) else (None, None)
        rows.append(_listing(
            source=source,
            provider_id=provider_id,
            url=_canonical_url(base_url, link.attrs["href"]),
            title=title,
            address=None,
            unit=None,
            grain="property",
            rent=rent,
            bedrooms=bedrooms,
            bathrooms=bathrooms,
            sqft=_square_feet(text),
            available_date=available or None,
            property_type="furnished home",
            pets=pets_flag,
            parking=parking_flag,
            observed_at=observed_at,
            notes=_join_notes(notes, pets_note, parking_note),
        ))
    return rows


def _portals():
    # portals.py builds on this module's helpers, so it is imported on first use.
    from . import portals
    return portals


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse(
    adapter: str,
    html: str | bytes,
    base_url: str,
    source_id: str,
    observed_at: str | None = None,
) -> list[dict]:
    """Parse one supported result page or normalized JSON feed without I/O.

    Unknown values remain ``None``.  An empty list alone does not mean the
    source is empty; ``collect_source`` separately requires an explicit empty
    message from a recognized source page.
    """

    adapter = adapter.strip().lower()
    if adapter not in PARSABLE_ADAPTERS:
        raise ValueError(f"unsupported collector adapter: {adapter!r}")
    if not source_id or not source_id.strip():
        raise ValueError("source_id is required")
    captured_at = observed_at or _utc_now()
    source_bytes = html if isinstance(html, bytes) else html.encode("utf-8")
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    if adapter == "json":
        rows = _parse_json(html, base_url, source_id.strip(), captured_at)
    elif adapter in _portals().PORTAL_ADAPTERS:
        text = html.decode("utf-8", errors="replace") if isinstance(html, bytes) else html
        rows = _portals().parse(adapter, text, base_url, source_id.strip(), captured_at)
    else:
        root = _document(html)
        parser = {
            "appfolio": _parse_appfolio,
            "managebuilding": _parse_managebuilding,
            "showmojo": _parse_showmojo,
            "craigslist": _parse_craigslist,
            "sabbaticalhomes": _parse_sabbaticalhomes,
        }[adapter]
        rows = parser(root, base_url, source_id.strip(), captured_at)
    for row in rows:
        if adapter != "json":
            _mark_room_ad(row)
        row["parser_version"] = PARSER_VERSIONS[adapter]
        row["source_content_sha256"] = source_hash
    return rows


@dataclass(frozen=True)
class _Fetch:
    status: int
    url: str
    body: bytes
    content_type: str
    error: str | None = None
    location: str | None = None


class _NoRedirect(request.HTTPRedirectHandler):
    """Hand redirects back so each one is checked and counted in the request bound."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _gunzip(body: bytes) -> bytes:
    return zlib.decompressobj(31).decompress(body, MAX_PAGE_BYTES + 1)


def _fetch_url(url: str, timeout: int, *, accept: str, user_agent: str = USER_AGENT) -> _Fetch:
    req = request.Request(url, headers={"User-Agent": user_agent, "Accept": accept, "Accept-Encoding": "gzip"})
    try:
        with request.build_opener(_NoRedirect()).open(req, timeout=timeout) as response:
            body = response.read(MAX_PAGE_BYTES + 1)
            if response.headers.get("Content-Encoding", "").lower() == "gzip":
                body = _gunzip(body)
            if len(body) > MAX_PAGE_BYTES:
                return _Fetch(response.status, response.geturl(), b"", "", "response exceeded 12 MiB limit")
            return _Fetch(
                response.status,
                response.geturl(),
                body,
                response.headers.get_content_type(),
            )
    except error.HTTPError as exc:
        body = exc.read(MAX_PAGE_BYTES + 1)
        content_type = exc.headers.get_content_type() if exc.headers else ""
        detail = f"HTTP {exc.code}"
        if 300 <= exc.code < 400:
            detail += "; redirect not followed"
        location = exc.headers.get("Location") if exc.headers else None
        return _Fetch(exc.code, exc.geturl(), body[:MAX_PAGE_BYTES], content_type, detail,
                      urljoin(url, location) if location else None)
    except (error.URLError, TimeoutError, OSError, zlib.error) as exc:
        return _Fetch(0, url, b"", "", f"{type(exc).__name__}: {exc}")


def _robots_url(page_url: str) -> str:
    parts = urlsplit(page_url)
    return urlunsplit((parts.scheme, parts.netloc, "/robots.txt", "", ""))


# Each host under these belongs to a different property manager.
_TENANT_DOMAINS = {"appfolio.com", "managebuilding.com"}


def _registrable_domain(url: str) -> str:
    """Last two host labels, or three under suffixes like co.uk; IPs and localhost whole."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    labels = host.split(".")
    if len(labels) < 2 or labels[-1].isdigit() or ":" in host:
        return host
    size = 3 if len(labels[-1]) == 2 and labels[-2] in {"ac", "co", "com", "edu", "gov", "net", "org"} else 2
    domain = ".".join(labels[-size:])
    return host if domain in _TENANT_DOMAINS else domain


def _same_site(url: str, origin: str) -> bool:
    """True for another page on the origin's own site, without dropping HTTPS."""
    target, source = urlsplit(url), urlsplit(origin)
    return (
        target.scheme in ("http", "https")
        and target.username is None
        and not (source.scheme == "https" and target.scheme == "http")
        and _registrable_domain(url) == _registrable_domain(origin)
    )


class Robots:
    """A robots.txt file, read the way search engines read it (RFC 9309).

    Python's own parser compares ``*`` and ``$`` as plain characters and takes the first rule that fits. Here
    ``*`` is any run of characters, ``$`` is the end of the address, the longest rule wins and Allow wins a tie.
    """

    def __init__(self, text: str = "") -> None:
        self.groups: dict[str, dict] = {}
        named: list[dict] = []
        in_names = False
        for line in text.lstrip("\ufeff").splitlines():
            key, colon, value = line.split("#", 1)[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not colon:
                continue
            if key == "user-agent":
                if not in_names:
                    named = []
                named.append(self.groups.setdefault(value.lower(), {"rules": [], "delay": None}))
                in_names = True
                continue
            if key not in ("allow", "disallow", "crawl-delay"):
                continue  # A Sitemap or unknown line belongs to no group.
            in_names = False
            for group in named:
                if key == "crawl-delay":
                    group["delay"] = value
                elif value:
                    group["rules"].append((len(value), key == "allow", self._pattern(value)))

    @staticmethod
    def _plain(path: str) -> str:
        return quote(unquote(path), safe="/?&=:;,+~!*'()@$%[]")

    @classmethod
    def _pattern(cls, rule: str) -> re.Pattern:
        ends = rule.endswith("$")
        parts = [re.escape(cls._plain(part)) for part in re.split(r"\*+", rule[:-1] if ends else rule)]
        return re.compile(".*?".join(parts) + (r"\Z" if ends else ""), re.S)

    def _group(self, user_agent: str) -> dict:
        product = user_agent.split("/")[0].lower()
        names = [name for name in self.groups if name != "*" and name and name in product]
        return self.groups.get(max(names, key=len) if names else "*") or {"rules": [], "delay": None}

    def can_fetch(self, user_agent: str, url: str) -> bool:
        parts = urlsplit(url)
        path = self._plain(urlunsplit(("", "", parts.path or "/", parts.query, "")))
        fits = [(length, allow) for length, allow, pattern in self._group(user_agent)["rules"] if pattern.match(path)]
        return max(fits)[1] if fits else True

    def crawl_delay(self, user_agent: str) -> str | None:
        return self._group(user_agent)["delay"]


def _robots_permission(page_url: str, timeout: int, user_agent: str = USER_AGENT,
                       cache: dict[str, Robots] | None = None) -> tuple[bool, str, int, float]:
    cache = {} if cache is None else cache
    host = urlsplit(page_url).netloc.lower()
    if host in cache:
        return _robots_answer(cache[host], page_url, user_agent, 0)
    robots_url = _robots_url(page_url)
    identity = {} if user_agent == USER_AGENT else {"user_agent": user_agent}
    accept = "text/plain,*/*;q=0.1"
    result = _fetch_url(robots_url, timeout, accept=accept, **identity)
    used = 1
    if result.location and 300 <= result.status < 400 and _same_site(result.location, page_url):
        result = _fetch_url(result.location, timeout, accept=accept, **identity)
        used = 2
    if not _same_site(result.url, page_url):
        return False, "robots.txt redirected to a different host; collection stopped", used, 0.0
    if result.status in (404, 410):
        cache[host] = Robots()
        return True, f"robots.txt absent (HTTP {result.status})", used, 0.0
    if result.status != 200:
        detail = result.error or f"HTTP {result.status}"
        return False, f"robots.txt unavailable ({detail}); collection stopped", used, 0.0
    parser = Robots(result.body.decode("utf-8", errors="replace"))
    cache[host] = parser
    return _robots_answer(parser, page_url, user_agent, used)


def _robots_answer(parser: Robots, page_url: str, user_agent: str,
                   used: int) -> tuple[bool, str, int, float]:
    if not parser.can_fetch(user_agent, page_url):
        return False, "robots.txt disallows this listings URL", used, 0.0
    raw_delay = parser.crawl_delay(user_agent)
    if raw_delay is None:
        raw_delay = parser.crawl_delay("*")
    try:
        delay = min(MAX_CRAWL_DELAY, max(0.0, float(raw_delay))) if raw_delay is not None else 0.0
    except (TypeError, ValueError):
        delay = 0.0
    return True, "robots.txt allows this path (use at your own risk; not a terms-of-use determination)", used, delay


def _access_settings(source: Mapping[str, object], settings: Mapping[str, object] | None) -> tuple[bool, str]:
    """Resolve respect_robots and user_agent: the source first, then the workspace, then defaults."""
    layers = [source, settings or {}]
    respect = next((layer["respect_robots"] for layer in layers if layer.get("respect_robots") is not None), True)
    if not isinstance(respect, bool):
        raise ValueError("respect_robots must be true or false")
    agent = next((layer["user_agent"] for layer in layers if layer.get("user_agent")), USER_AGENT)
    if not isinstance(agent, str) or not agent.strip() or len(agent) > 300 or not agent.isascii() or not agent.isprintable():
        raise ValueError("user_agent must be one line of up to 300 plain characters")
    return respect, agent.strip()


def _blocked_page(html: str) -> bool:
    lowered = html.lower()
    markers = (
        "access denied",
        "attention required! | cloudflare",
        "cf-chl-",
        "captcha",
        "verify you are human",
        "unusual traffic",
        "<title>client challenge",
        "press &amp; hold",
        "press & hold",
    )
    return any(marker in lowered for marker in markers)


def _explicit_empty(adapter: str, html: str) -> bool:
    if adapter == "json":
        try:
            document = json.loads(html)
        except (json.JSONDecodeError, TypeError):
            return False
        records = document.get("listings") if isinstance(document, dict) else document
        return isinstance(records, list) and not records
    if adapter in _portals().PORTAL_ADAPTERS:
        return _portals().explicit_empty(adapter, html)
    lowered = _clean(html).lower()
    if adapter == "managebuilding":
        return (
            "id=\"rentals-container\"" in lowered or "id='rentals-container'" in lowered
        ) and "there are no available rentals at this time" in lowered
    if adapter == "showmojo":
        return "js-no-listings" in lowered and "js-listing not-active" not in lowered
    if adapter == "craigslist":
        if '"itemlistelement":[]' in lowered.replace(" ", "") and "ld_searchpage_results" in lowered:
            return True
        return "cl-search-view" in lowered and any(
            message in lowered for message in ("no results", "nothing found", "zero results")
        )
    if adapter == "sabbaticalhomes":
        return bool(re.search(r"explore\s+0\s+home rental listings", lowered))
    has_shell = "js-listings-container" in lowered or "id=\"result_container\"" in lowered
    messages = (
        "there are no available listings at this time",
        "no available listings were found",
        "no listings match your search",
        "we currently have no available properties for rent",  # not "No vacancies found": AppFolio hides that on every page, homes or none
    )
    return has_shell and any(message in lowered for message in messages)


def _html_next_url(payload: str, page_url: str) -> str | None:
    root = _document(payload)
    next_link = _first(
        root,
        lambda node: node.tag == "a"
        and bool(node.attrs.get("href"))
        and (
            "next" in node.attrs.get("rel", "").lower().split()
            or "next" in _classes(node)
            or _text(node).strip().lower() in {"next", "next page", "›", "»"}
        ),
    )
    return urljoin(page_url, next_link.attrs["href"]) if next_link else None


def _json_next_url(payload: str, page_url: str) -> str | None:
    try:
        document = json.loads(payload)
    except json.JSONDecodeError:
        return None
    if not isinstance(document, dict):
        return None
    candidate: object = document.get("next_url") or document.get("next")
    if not candidate and isinstance(document.get("links"), dict):
        candidate = document["links"].get("next")
    if not candidate and isinstance(document.get("pagination"), dict):
        pagination = document["pagination"]
        candidate = pagination.get("next_url") or pagination.get("next")
    if isinstance(candidate, dict):
        candidate = candidate.get("href") or candidate.get("url")
    if isinstance(candidate, str) and candidate.strip():
        return urljoin(page_url, candidate.strip())
    if document.get("has_more") is True:
        parts = urlsplit(page_url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        cursor = document.get("next_cursor")
        if cursor not in (None, ""):
            query["cursor"] = str(cursor)
        else:
            current = _coerce_number(document.get("page") or query.get("page") or 1)
            if not isinstance(current, int):
                return None
            query["page"] = str(current + 1)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
    return None


def _bounded_int(value: object, default: int, maximum: int, field_name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a positive integer") from None
    if parsed < 1 or parsed > maximum:
        raise ValueError(f"{field_name} must be between 1 and {maximum}")
    return parsed


def _search_number(search: Mapping[str, object], *keys: str) -> float | None:
    for key in keys:
        if key in search and search[key] not in (None, ""):
            value = _coerce_number(search[key])
            if value is None:
                raise ValueError(f"search.{key} must be numeric")
            return float(value)
    return None


def max_rent(search: Mapping[str, object]) -> float | None:
    """The brief's monthly ceiling, from a total or from a per-person budget."""
    limit = _search_number(search, "rent_max", "max_rent", "price_max", "budget_max")
    if limit is None:
        residents = _search_number(search, "residents")
        budget_per_person = _search_number(search, "budget_per_person")
        if residents is not None and budget_per_person is not None:
            limit = residents * budget_per_person
    return limit


# A home up to a tenth over the rent limit is kept, so it can be shown as a close call.
CLOSE_RENT = 1.1


def _filter_listings(rows: list[dict], search: Mapping[str, object]) -> tuple[list[dict], int]:
    """Apply known-fact filters; unknown values stay in the review queue."""

    bounds = {
        "rent": (
            _search_number(search, "rent_min", "price_min"),
            (max_rent(search) or 0) * CLOSE_RENT or None,
        ),
        "bedrooms": (
            _search_number(search, "bedrooms_min", "min_bedrooms", "beds_min"),
            _search_number(search, "bedrooms_max", "beds_max"),
        ),
        "bathrooms": (
            _search_number(search, "bathrooms_min", "min_bathrooms", "baths_min"),
            _search_number(search, "bathrooms_max", "baths_max"),
        ),
        "sqft": (
            _search_number(search, "sqft_min", "min_sqft"),
            _search_number(search, "sqft_max"),
        ),
    }
    requested_types = search.get("property_types") or search.get("property_type")
    if isinstance(requested_types, str):
        types = {requested_types.strip().lower()}
    elif isinstance(requested_types, (list, tuple, set)):
        types = {str(value).strip().lower() for value in requested_types if str(value).strip()}
    elif requested_types is None:
        types = set()
    else:
        raise ValueError("search.property_types must be a string or array")
    pets_required = search.get("pets_required") is True
    parking_required = search.get("parking_required") is True

    kept: list[dict] = []
    dropped = 0
    for row in rows:
        mismatch = False
        for field_name, (minimum, maximum) in bounds.items():
            value = row.get(field_name)
            if value is None and field_name == "rent":
                value = row.get("total_monthly_cost")
            if value is None:
                continue
            number = float(value)
            if minimum is not None and number < minimum or maximum is not None and number > maximum:
                mismatch = True
                break
        property_type = row.get("property_type")
        if not mismatch and types and property_type is not None and str(property_type).strip().lower() not in types:
            mismatch = True
        if not mismatch and pets_required and row.get("pets") is not None:
            mismatch = str(row["pets"]).strip().lower() in {"no", "false", "none", "not allowed", "no pets"}
        if not mismatch and parking_required and row.get("parking") is not None:
            mismatch = str(row["parking"]).strip().lower() in {"no", "false", "none", "not available", "no parking"}
        if mismatch:
            dropped += 1
        else:
            kept.append(row)
    return kept, dropped


def _coverage(rows: list[dict], *, pages_attempted: int = 0, pages_succeeded: int = 0,
              parsed: int | None = None, duplicates: int = 0, filtered: int = 0) -> dict:
    return {
        "pages_attempted": pages_attempted,
        "pages_succeeded": pages_succeeded,
        "records_parsed": len(rows) if parsed is None else parsed,
        "records_returned": len(rows),
        "duplicates_skipped": duplicates,
        "known_rent": sum(row.get("rent") is not None for row in rows),
        "known_bedrooms": sum(row.get("bedrooms") is not None for row in rows),
        "known_coordinates": sum(row.get("lat") is not None for row in rows),
        "known_sqft": sum(row.get("sqft") is not None for row in rows),
        "unknown_sqft_retained": sum(row.get("sqft") is None for row in rows),
        "filtered_known_mismatches": filtered,
    }


def _result(status: str, message: str, requests: int | None, listings: list[dict] | None = None, *,
            partial: bool = False, coverage: dict | None = None, errors: list[str] | None = None,
            resume_url: str | None = None, stopped_early: bool = False) -> dict:
    rows = listings or []
    result = {
        "status": status,
        "listings": rows,
        "message": message,
        "requests": requests,
        "partial": partial,
        "coverage": coverage or _coverage(rows),
        "errors": errors or [],
    }
    if resume_url:
        result["resume_url"] = resume_url
    if stopped_early:  # The site had more ads than one search is allowed to read.
        result["stopped_early"] = True
    return result


def _fetch_with_retry(url: str, timeout: int, *, accept: str, retries: int,
                      request_budget: int, user_agent: str = USER_AGENT) -> tuple[_Fetch, int]:
    identity = {} if user_agent == USER_AGENT else {"user_agent": user_agent}
    attempts = 0
    result = _Fetch(0, url, b"", "", "request budget exhausted")
    while attempts < request_budget:
        result = _fetch_url(url, timeout, accept=accept, **identity)
        attempts += 1
        if result.status not in (0, 408, 500, 502, 503, 504) or attempts > retries:
            break
    return result, attempts


def _record_mapping(value: object) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if hasattr(value, "model_dump"):
        mapped = value.model_dump(mode="json")
        return dict(mapped) if isinstance(mapped, Mapping) else {}
    if hasattr(value, "dict"):
        mapped = value.dict()
        return dict(mapped) if isinstance(mapped, Mapping) else {}
    return {}


def _nested(record: Mapping[str, Any], *paths: str) -> object:
    for path in paths:
        value: object = record
        for part in path.split("."):
            if not isinstance(value, Mapping) or part not in value:
                value = None
                break
            value = value[part]
        if value not in (None, "", [], {}):
            return value
    return None


def _homeharvest_rows(raw: object, source_id: str, observed_at: str) -> list[dict]:
    if hasattr(raw, "to_dict"):
        records = raw.to_dict(orient="records")
    elif isinstance(raw, (list, tuple)):
        records = list(raw)
    else:
        raise ValueError("HomeHarvest returned an unsupported result type")
    rows: list[dict] = []
    for index, value in enumerate(records):
        record = _record_mapping(value)
        if not record:
            continue
        provider_id = _nested(record, "listing_id", "property_id", "mls_id", "mls")
        if provider_id in (None, ""):
            provider_id = hashlib.sha256(json.dumps(record, sort_keys=True, default=str).encode()).hexdigest()[:24]
        full_baths = _coerce_number(_nested(record, "description.full_baths", "full_baths", "baths_full", "bathrooms"))
        half_baths = _coerce_number(_nested(record, "description.half_baths", "half_baths", "baths_half")) or 0
        bathrooms = (float(full_baths) + 0.5 * float(half_baths)) if full_baths is not None else None
        address_value = _nested(record, "address.formatted_address", "formatted_address", "full_street_line")
        if not address_value:
            address_value = ", ".join(
                str(part) for part in (
                    _nested(record, "address.street", "street"),
                    _nested(record, "address.city", "city"),
                    _nested(record, "address.state", "state"),
                    _nested(record, "address.zip_code", "zip_code"),
                ) if part
            )
        exact_rent = _coerce_number(_nested(record, "list_price", "price"))
        rent_min = _coerce_number(_nested(record, "list_price_min"))
        rent_max = _coerce_number(_nested(record, "list_price_max"))
        rent_note = None
        if exact_rent is None and rent_min is not None and rent_min == rent_max:
            exact_rent = rent_min
        elif exact_rent is None and (rent_min is not None or rent_max is not None):
            rent_note = f"Advertised rent range: {rent_min if rent_min is not None else 'unknown'} to {rent_max if rent_max is not None else 'unknown'}"
        description_text = _as_text(_nested(record, "description.text", "text"))
        raw_pets = _nested(record, "pet_policy", "pets")
        if raw_pets is None and description_text:
            pet_match = re.search(r"\b(?:no\s+pets?|pet[- ]friendly|(?:cats?|dogs?|pets?)\s+(?:ok|allowed|welcome|not\s+allowed))\b[^.;]{0,40}", description_text, re.I)
            raw_pets = _clean(pet_match.group(0)) if pet_match else None
        pets_flag, pets_note = _parse_pets_flag(raw_pets)
        parking_flag, parking_note = _parse_parking_flag(_nested(record, "parking", "parking_garage", "description.garage", "garage"))
        concession_months, concession_text = _extract_concession(description_text or "")
        row = _listing(
            source=source_id,
            provider_id=str(provider_id),
            url=_as_text(_nested(record, "property_url", "permalink", "url")),
            title=_as_text(_nested(record, "style", "description.type", "property_type")),
            address=_as_text(address_value),
            unit=_as_text(_nested(record, "address.unit", "unit")),
            grain="unit" if _nested(record, "address.unit", "unit") else "property",
            rent=exact_rent,
            bedrooms=_coerce_number(_nested(record, "description.beds", "beds", "bedrooms")),
            bathrooms=bathrooms,
            sqft=_coerce_number(_nested(record, "description.sqft", "sqft")),
            property_type=_as_text(_nested(record, "description.type", "property_type", "style")),
            amenities=_string_list(_nested(record, "tags", "amenities"), "amenities"),
            pets=pets_flag,
            parking=parking_flag,
            observed_at=observed_at,
            notes=_join_notes(rent_note, pets_note, parking_note),
            concession_months=concession_months,
            concession_text=concession_text,
        )
        row["lat"] = _coerce_number(_nested(record, "location.latitude", "latitude"))
        row["lon"] = _coerce_number(_nested(record, "location.longitude", "longitude"))
        row["parser_version"] = PARSER_VERSIONS["homeharvest"]
        row["source_content_sha256"] = hashlib.sha256(
            json.dumps(record, sort_keys=True, default=str).encode()
        ).hexdigest()
        rows.append(row)
    return rows


def _collect_homeharvest(source: Mapping[str, object], source_id: str) -> dict:
    search = source.get("search") or {}
    if not isinstance(search, Mapping):
        return _result("error", "source search must be an object", 0)
    location = search.get("location") or search.get("city")
    if not isinstance(location, str) or not location.strip():
        return _result("error", "HomeHarvest requires search.location", 0)
    try:
        module = importlib.import_module("homeharvest")
        scrape_property = getattr(module, "scrape_property")
    except (ImportError, AttributeError):
        return _result("error", "Optional dependency missing: install the collect extra (uv sync --extra collect in a checkout)", 0)
    try:
        max_listings = _bounded_int(source.get("max_listings"), 200, MAX_LISTINGS, "max_listings")
        kwargs: dict[str, object] = {
            "location": location.strip(),
            "listing_type": "for_rent",
            "limit": max_listings,
            "parallel": False,
            "extra_property_data": False,
        }
        aliases = {
            "beds_min": ("beds_min", "bedrooms_min", "min_bedrooms"),
            "beds_max": ("beds_max", "bedrooms_max"),
            "baths_min": ("baths_min", "bathrooms_min", "min_bathrooms"),
            "baths_max": ("baths_max", "bathrooms_max"),
            "price_min": ("price_min", "rent_min"),
            "price_max": ("price_max", "rent_max", "max_rent", "budget_max"),
            "past_days": ("past_days",),
        }
        for target, keys in aliases.items():
            for key in keys:
                if search.get(key) not in (None, ""):
                    kwargs[target] = search[key]
                    break
        # Deliberately omit sqft_min/max: provider-side filtering could silently
        # discard records whose square footage is unknown.
        raw = scrape_property(**kwargs)
        rows = _homeharvest_rows(raw, source_id, _utc_now())
        reached_limit = len(rows) >= max_listings
        rows, filtered = _filter_listings(rows, search)
        partial = reached_limit
        message = (
            f"HomeHarvest returned {len(rows)} normalized rental record(s). "
            "The library does not expose an exact underlying HTTP request count."
        )
        if partial:
            message += " Result reached max_listings and may be partial."
        return _result("success" if rows else "empty", message, None, rows, partial=partial, stopped_early=partial,
                       coverage=_coverage(rows, parsed=len(rows) + filtered, filtered=filtered))
    except Exception as exc:
        return _result("error", f"HomeHarvest failed: {type(exc).__name__}: {exc}", None,
                       errors=[f"{type(exc).__name__}: {exc}"])


def collect_source(source: Mapping[str, object], *, timeout: int = 20,
                   settings: Mapping[str, object] | None = None, whole_city: bool = False,
                   pending: list[str] | None = None,
                   on_page: Callable[[list[dict], list[str]], None] | None = None) -> dict:
    """Collect one source under explicit page, listing, request, and site bounds.

    ``settings`` holds the workspace-wide ``respect_robots`` and ``user_agent``;
    the same keys on the source win. ``whole_city`` reads every home with no size
    or rent limit. ``on_page`` is told each page's new homes and the pages still
    to read, and ``pending`` carries on from such a list.
    """

    source_id = str(source.get("id", "")).strip()
    adapter = str(source.get("adapter", "")).strip().lower()
    page_url = str(source.get("url", "")).strip()
    permission_note = str(source.get("permission_note", "")).strip()
    if not source_id:
        return _result("error", "source id is required", 0)
    if adapter not in SUPPORTED_ADAPTERS:
        return _result("error", f"unsupported adapter {adapter!r}", 0)
    if source.get("enabled") is not True:
        return _result("error", "source is disabled; no network request made", 0)
    if not permission_note:
        return _result("error", "permission_note is required; no network request made", 0)
    if not isinstance(timeout, (int, float)) or timeout <= 0:
        return _result("error", "timeout must be positive", 0)
    if adapter == "assisted":
        return _result(
            "unimplemented",
            str(source.get("assisted_reason") or "No scripted collector is implemented for this source; use the documented user-assisted workflow."),
            0,
        )
    if adapter == "homeharvest":
        return _collect_homeharvest(source, source_id)

    parts = urlsplit(page_url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return _result("error", "source URL must be an absolute HTTP(S) URL", 0)
    try:
        max_pages = _bounded_int(source.get("max_pages"), 1, MAX_PAGES, "max_pages")
        max_listings = _bounded_int(source.get("max_listings"), 500, MAX_LISTINGS, "max_listings")
        retries = _bounded_int(source.get("retries"), 1, 2, "retries")
        default_requests = min(MAX_REQUESTS, 1 + max_pages + min(max_pages, 2))
        max_requests = _bounded_int(source.get("max_requests"), default_requests, MAX_REQUESTS, "max_requests")
        respect_robots, user_agent = _access_settings(source, settings)
    except ValueError as exc:
        return _result("error", str(exc), 0)
    if whole_city:
        max_pages, max_listings, max_requests = CITY_LIMITS
        source = {**source, "search": {}}
    if max_requests < 2:
        return _result("error", "max_requests must leave room for robots.txt and one page", 0)
    search = source.get("search") or {}
    if not isinstance(search, Mapping):
        return _result("error", "source search must be an object", 0)
    paged_by_portal = adapter == "craigslist" or adapter in _portals().PORTAL_ADAPTERS
    try:
        start_url = str(source.get("resume_url") or _portals().search_url(adapter, page_url, search)).strip()
    except ValueError as exc:
        return _result("error", str(exc), 0)
    from . import feeds
    queue = list(pending or []) if source.get("resume_url") else list(pending or feeds.start_urls(adapter, page_url, search, whole_city, source.get("city_page")))
    if queue:
        start_url = queue.pop(0)
    if not _same_site(start_url, page_url):
        return _result("error", "resume_url must use the configured source host", 0)

    requests_made, crawl_delay = 0, 0.0
    robots_message = "robots.txt not checked (respect_robots is off)"
    robots_cache: dict[str, Robots] = {}

    def permitted(url: str) -> bool:
        """Check each URL against its host's robots.txt, fetching that file once."""
        nonlocal requests_made, crawl_delay, robots_message
        if not respect_robots:
            return True
        allowed, robots_message, used, delay = _robots_permission(url, timeout, user_agent, robots_cache)
        requests_made += used
        crawl_delay = max(crawl_delay, delay)
        return allowed

    if not permitted(start_url):
        return _result("blocked", robots_message, requests_made)
    current_host = urlsplit(start_url).netloc.lower()

    accept = "application/json,application/*+json" if adapter in ("json", "domu") else "text/html,application/xhtml+xml"
    rows: list[dict] = []
    seen_ids: set[str] = set()
    seen_pages: set[str] = set()
    errors: list[str] = []
    duplicates = 0
    pages_attempted = 0
    pages_succeeded = 0
    next_url: str | None = start_url
    first_url = start_url
    redirects = 0
    explicit_empty = False
    listing_cap_truncated = False
    given_up = failures = 0

    while next_url and pages_attempted < max_pages and len(rows) < max_listings and requests_made < max_requests:
        if next_url in seen_pages:
            errors.append(f"pagination repeated URL: {next_url}")
            break
        if urlsplit(next_url).netloc.lower() != current_host:
            errors.append("pagination pointed to a different host; collection stopped")
            break
        if not permitted(next_url):
            errors.append(f"next page blocked: {robots_message}")
            break
        seen_pages.add(next_url)
        if pages_attempted > 0:
            _sleep(max(crawl_delay, 2 * PAGE_DELAY if whole_city else PAGE_DELAY))
        request_budget = max_requests - requests_made
        fetched, attempts = _fetch_with_retry(
            next_url, timeout, accept=accept, retries=retries, request_budget=request_budget, user_agent=user_agent
        )
        requests_made += attempts
        if fetched.location and 300 <= fetched.status < 400 and redirects < MAX_REDIRECTS:
            if not _same_site(fetched.location, page_url):
                errors.append(f"listings request redirected to a different host ({urlsplit(fetched.location).netloc}); not followed")
                break
            if requests_made + 1 >= max_requests:
                errors.append("request budget used up before a redirect could be followed")
                break
            if not permitted(fetched.location):
                errors.append(f"redirect blocked: {robots_message}")
                break
            redirects += 1
            next_url = fetched.location
            current_host = urlsplit(next_url).netloc.lower()
            continue
        pages_attempted += 1
        if urlsplit(fetched.url).netloc.lower() != current_host:
            errors.append("listings request redirected to a different host whose robots policy was not checked")
            break
        if fetched.status in (401, 403, 429):
            errors.append(f"listings request blocked (HTTP {fetched.status}); no bypass attempted")
            break
        if fetched.status == 404 and paged_by_portal and pages_attempted == 1:
            return _result("empty", "No results page for this city (HTTP 404); the portal may not cover it.",
                           requests_made, coverage=_coverage([], pages_attempted=1), errors=["HTTP 404"])
        if fetched.status != 200 or fetched.error:
            errors.append(f"listings request failed ({fetched.error or f'HTTP {fetched.status}'})")
            failures += 1
            if whole_city and queue and failures < MAX_FAILURES:  # One bad page must not lose the rest of the city.
                next_url = queue.pop(0)
                continue
            break
        failures = 0
        json_content = fetched.content_type in ("application/json", "text/json") or fetched.content_type.endswith("+json")
        html_content = fetched.content_type in ("text/html", "application/xhtml+xml", "")
        if (not json_content if adapter in ("json", "domu") else not html_content):
            errors.append(f"unexpected content type {fetched.content_type!r}")
            break
        payload = fetched.body.decode("utf-8", errors="replace")
        try:
            page_rows = parse(adapter, fetched.body, fetched.url, source_id, observed_at=_utc_now())
            # Listing pages can mention a captcha in a contact form; a challenge page has no listings.
            explicit_empty = not page_rows and _explicit_empty(adapter, payload)
            if not page_rows and not explicit_empty and adapter != "json" and _blocked_page(payload):
                errors.append("response is a block or human-verification page; no bypass attempted")
                break
            if not page_rows and not explicit_empty and adapter in ("zumper", "domu"):
                errors.append("a results page came back without its data, so the list may not be finished")
                break
        except Exception as exc:
            errors.append(f"parser failed: {type(exc).__name__}: {exc}")
            break
        pages_succeeded += 1
        if pages_succeeded == 1:
            first_url = fetched.url
        if not page_rows and pages_succeeded > 1 and paged_by_portal:
            next_url = queue.pop(0) if queue else None  # past the end of these results
            continue
        if not page_rows and not explicit_empty:
            errors.append("No recognized listing cards or explicit empty-state evidence; source markup may have changed.")
            break
        fresh = len(rows)
        for row in page_rows:
            if row["source_id"] in seen_ids:
                duplicates += 1
                continue
            if len(rows) >= max_listings:
                listing_cap_truncated = True
                break
            seen_ids.add(row["source_id"])
            rows.append(row)
        if adapter == "json":
            candidate = _json_next_url(payload, fetched.url)
        elif (split := feeds.more_urls(adapter, payload, fetched.url, page_rows)) and (whole_city or adapter != "craigslist"):
            candidate = None
            queue[:0] = split[0]
            given_up += split[1]
        elif paged_by_portal:
            candidate = _portals().next_url(adapter, payload, fetched.url, first_url, page_rows, search)
        else:
            candidate = _html_next_url(payload, fetched.url)
        if candidate and urlsplit(candidate).netloc.lower() != current_host:
            errors.append("pagination pointed to a different host; collection stopped")
            next_url = candidate
            break
        next_url = None if explicit_empty else candidate
        if next_url is None and queue:
            next_url = queue.pop(0)
        if on_page:
            on_page(rows[fresh:], [url for url in (next_url, *queue) if url])

    try:
        filtered_rows, filtered = _filter_listings(rows, search)
    except ValueError as exc:
        return _result("error", str(exc), requests_made, coverage=_coverage(
            rows, pages_attempted=pages_attempted, pages_succeeded=pages_succeeded,
            parsed=len(rows) + duplicates, duplicates=duplicates,
        ))
    if adapter in ("apartmentlist", "rentable", "affordablehousing"):
        _portals().locate_us_rows(filtered_rows)
    if adapter != "json":
        _portals().mark_income_limits(filtered_rows)
    if adapter in ("apartmentlist", "rentable", "affordablehousing"):
        placed = sum(row["lat"] is not None for row in filtered_rows)
        robots_message += f"; {placed} of {len(filtered_rows)} placed on the map from their address"
    cap_partial = listing_cap_truncated or bool(next_url) and (
        len(rows) >= max_listings or pages_attempted >= max_pages or requests_made >= max_requests
    )
    if given_up:
        errors.append(f"{given_up} result list(s) were longer than the site shows and could not be split further")
    if whole_city and errors:
        cap_partial = cap_partial or bool(queue)
    partial = bool(errors) or cap_partial
    coverage = _coverage(
        filtered_rows,
        pages_attempted=pages_attempted,
        pages_succeeded=pages_succeeded,
        parsed=len(rows) + duplicates,
        duplicates=duplicates,
        filtered=filtered,
    )
    if filtered_rows:
        status = "partial" if partial else "success"
        message = (
            f"Parsed {len(filtered_rows)} listing record(s) across {pages_succeeded} page(s); {robots_message}."
        )
        if cap_partial:
            message += " Partial result: pagination remains after a configured page, listing, or request cap was reached."
        if errors:
            message += f" Partial result: {errors[-1]}"
        resume_url = next_url if partial and not listing_cap_truncated else None
        return _result(status, message, requests_made, filtered_rows, partial=partial,
                       coverage=coverage, errors=errors, resume_url=resume_url, stopped_early=cap_partial)
    if cap_partial and not errors:
        return _result(
            "partial",
            "No parsed records survived known-fact filters before a configured page, listing, or request cap was reached; the result remains partial.",
            requests_made,
            partial=True,
            coverage=coverage,
            resume_url=next_url if not listing_cap_truncated else None,
        )
    if errors:
        blocked = any(
            "blocked" in value or "human-verification" in value or "different host" in value
            for value in errors
        )
        return _result("blocked" if blocked else "error", errors[-1], requests_made,
                       partial=False, coverage=coverage, errors=errors, resume_url=next_url)
    if explicit_empty or rows and filtered:
        message = (
            "Recognized source page explicitly reports no available rentals."
            if explicit_empty and not rows
            else "All parsed records had known facts outside the configured search; unknown facts were retained."
        )
        return _result("empty", f"{message} {robots_message}.", requests_made,
                       coverage=coverage)
    return _result("error", "No listing records were returned.", requests_made, coverage=coverage)


__all__ = ["PARSER_VERSIONS", "SUPPORTED_ADAPTERS", "collect_source", "parse"]
