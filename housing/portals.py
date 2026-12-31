"""City-wide portals: search URLs built from the brief, page parsers, and pagination.

Every portal here answered Goldblum's own user agent over ordinary HTTP. The
functions are pure except ``locate_us_rows``; ``collectors.collect_source``
does the fetching, pacing, and robots checks.
"""

from __future__ import annotations

import csv
from functools import lru_cache
import gzip
import importlib.resources
import io
import json
import re
from statistics import median
from typing import Any, Iterator, Mapping
from urllib import error, request
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit
import uuid

from . import collectors as base, feeds
from .cities_meta import _norm, _place_key, _places, distance_km, resolve_city_meta

PORTAL_ADAPTERS = ("apartmentlist", "rentable", "affordablehousing", "rightmove", "kijiji", "zumper", "domu")
CENSUS_BATCH = "https://geocoding.geo.census.gov/geocoder/locations/addressbatch"
HUD_TAX_CREDIT = "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/LIHTC/FeatureServer/0/query"
CRAIGSLIST_RADIUS_MILES = 12
CRAIGSLIST_FULL_PAGE = 150  # the static page stops near 350 postings, fewer once repeats are folded


# ---- search URLs -----------------------------------------------------------

def _slug(text: str) -> str:
    return _norm(text).replace(" ", "-")


@lru_cache(maxsize=1)
def _redfin_cities() -> dict[tuple[str, str], str]:
    data = importlib.resources.files("housing").joinpath("cities", "redfin.tsv.gz").read_bytes()
    rows = (line.split("\t") for line in gzip.decompress(data).decode("utf-8").splitlines())
    return {(state, _place_key(name.replace("-", " "))): number for state, name, number in rows}


def browser_pages(name: str, state: str) -> list[tuple[str, str, str, str]]:
    """Id, name, recipe and city page of each portal that only a real browser can read."""
    name = re.sub(r"^New York City$", "New York", name)
    slug = f"{_slug(name)}-{state.lower()}"
    number = _redfin_cities().get((state, _place_key(name)))
    long = re.sub(r"^st-", "saint-", slug)  # Zillow and Apartments.com spell out Saint Paul
    borough = state == "NY" and re.fullmatch(r"(?:the-)?(brooklyn|queens|bronx|manhattan|staten-island)-ny", slug)
    pages = [
        ("zillow", "Zillow", "zillow",
         f"https://www.zillow.com/{f'{borough.group(1)}-new-york-ny' if borough else long}/rentals/"),
        ("redfin", "Redfin", "redfin", f"https://www.redfin.com/city/{number}/{state}/{_slug(name).title()}/rentals"),
        ("apartments-com", "Apartments.com", "apartments", f"https://www.apartments.com/{long}/"),
        ("rentcafe", "RentCafe", "rentcafe", f"https://www.rentcafe.com/apartments-for-rent/{slug}/"),
        ("compass", "Compass", "compass", f"https://www.compass.com/for-rent/{slug}/"),
    ]
    return [page for page in pages if number or page[0] != "redfin"]


def browser_search(recipe: str | None, url: str, search: Mapping[str, object]) -> tuple[str, dict[str, int]]:
    """A browser portal's city page with the brief filled in, and which limits that address holds.

    Only filters whose address form is known are added; the rest are set on the page. An address that already
    carries filters is the user's own and is left alone.
    """
    beds, rent = _beds(search), base.max_rent(search)
    rent = int(rent) if rent else None
    path = urlsplit(url).path
    if urlsplit(url).query:
        return url, {}
    if recipe == "zillow" and beds and re.fullmatch(r"/[a-z0-9-]+/rentals/", path):
        return f"{url}{beds}-_beds/", {"min_bedrooms": beds}
    if recipe == "apartments" and (beds or rent) and re.fullmatch(r"/[a-z0-9-]+/", path):
        size = f"min-{beds}-bedrooms" if beds else ""
        words = "-".join(part for part in (size, f"under-{rent}" if rent else "") if part)
        return f"{url}{words}/", {k: v for k, v in (("min_bedrooms", beds), ("max_rent", rent)) if v}
    if recipe == "redfin" and (beds or rent) and re.fullmatch(r"/city/\d+/[A-Z]{2}/[^/]+/rentals", path):
        limits = [f"min-beds={beds}" if beds else "", f"max-price={rent}" if rent else ""]
        return f"{url}/filter/{','.join(filter(None, limits))}", {k: v for k, v in (("min_bedrooms", beds), ("max_rent", rent)) if v}
    return url, {}


def _with_query(url: str, updates: Mapping[str, object]) -> str:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    for key, value in updates.items():
        if value is None:
            query.pop(key, None)
        else:
            query[key] = str(value)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def _query(url: str) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))


def _beds(search: Mapping[str, object]) -> int | None:
    value = base._search_number(search, "bedrooms_min", "min_bedrooms", "beds_min")
    return int(value) if value is not None and value >= 1 else None


def _ask_up_to(search: Mapping[str, object]) -> float | None:
    """Ask a site for a tenth more than the limit, so a home just over it can still show up as a close call."""
    rent = base.max_rent(search)
    return rent * base.CLOSE_RENT if rent else None


def search_url(adapter: str, url: str, search: Mapping[str, object]) -> str:
    """Apply the brief's bedrooms and budget to a portal URL.

    Runs at collection time, so changing the brief changes the next request and
    a filter already in the user's own URL always wins.
    """
    beds, rent = _beds(search), _ask_up_to(search)
    if adapter == "craigslist":
        parts = urlsplit(url)
        # Saved workspaces hold the pre-2026 form, https://austin.craigslist.org/search/apa
        old = re.fullmatch(r"([a-z0-9-]+)\.craigslist\.org", parts.netloc.lower())
        if old and old.group(1) != "www" and parts.path.rstrip("/") == "/search/apa":
            url = _with_query(f"https://www.craigslist.org/search/area/{old.group(1)}?cat=apa&{parts.query}", {})
        given = _query(url)
        wanted = {"min_bedrooms": beds, "max_price": round(rent) if rent else None}
        return _with_query(url, {k: v for k, v in wanted.items() if v is not None and k not in given})
    if adapter == "rentable" and beds and re.fullmatch(r"/[a-z0-9-]+/?", urlsplit(url).path):
        return _with_query(url.split("?")[0].rstrip("/") + f"/{min(beds, 4)}-bedroom-apartments-for-rent", {})
    if adapter == "affordablehousing" and beds and re.fullmatch(r"/[a-z0-9-]+/?", urlsplit(url).path):
        return _with_query(url.split("?")[0].rstrip("/") + f"/{min(beds, 5)}-bed/", {})
    if adapter == "kijiji" and beds:
        match = re.fullmatch(r"(.*/b-[^/]+/[^/]+)/(c37l\d+)", url)
        if match:
            # Kijiji lists exact sizes, so ask for this size and each larger one.
            sizes = "__".join(
                f"{n}+bedroom{'s' if n > 1 else ''}" + (f"__{n}+bedroom+den" if n < 5 else "")
                for n in range(min(beds, 5), 6)
            )
            return f"{match.group(1)}/{sizes}/{match.group(2)}a27949001"
    if adapter == "rightmove":
        return _rightmove_filters(url, beds, rent) if "/find.html" in url else url
    return url


def _rightmove_filters(url: str, beds: int | None, rent: float | None) -> str:
    given = _query(url)
    wanted = {"minBedrooms": beds, "maxPrice": round(rent) if rent else None}
    return _with_query(url, {k: v for k, v in wanted.items() if v is not None and k not in given})


def next_url(adapter: str, payload: str, page_url: str, first_url: str, rows: list[dict],
             search: Mapping[str, object]) -> str | None:
    """The next result page, or None when the portal has no more."""
    if adapter == "craigslist":
        return _craigslist_next(page_url, first_url, rows)
    if adapter == "apartmentlist":
        counts = re.search(r'\\?"pageSize\\?":(\d+),\\?"totalCount\\?":(\d+)', payload)
        path, page = _path_page(page_url, r"/page-(\d+)$")
        if counts and page * int(counts.group(1)) < int(counts.group(2)):
            return _with_path(page_url, f"{path}/page-{page + 1}")
        return None
    if adapter == "rentable":
        page = int(_query(page_url).get("page") or 1)
        if re.search(rf"[?&;]page={page + 1}\b", payload):
            return _with_query(page_url, {"page": page + 1})
        return _next_size(page_url, urlsplit(page_url).path, r"/(\d)-bedroom-", 4)
    if adapter == "affordablehousing":
        path, page = _path_page(page_url, r"/page-(\d+)$")
        if re.search(rf"/page-{page + 1}\b", payload):
            return _with_path(page_url, f"{path}/page-{page + 1}/")
        return _next_size(page_url, path + "/", r"/(\d)-bed/", 5)
    if adapter == "rightmove":
        results = _rightmove_results(payload)
        listing = urljoin(page_url, str(results.get("listViewUrl") or ""))
        filtered = _rightmove_filters(listing, _beds(search), _ask_up_to(search))
        if "/find.html" not in urlsplit(page_url).path:
            return filtered  # the city page only told us the location id
        index = int(_query(page_url).get("index") or 0) + 24
        total = base._coerce_number(results.get("resultCount")) or 0
        return _with_query(filtered, {"index": index}) if index < min(total, 1008) else None
    if adapter == "kijiji":
        pages = _kijiji_results(payload).get("pagination") or {}
        path, page = _path_page(page_url, r"/page-(\d+)(?=/c37)")
        if page * int(pages.get("limit") or 40) < int(pages.get("totalCount") or 0):
            head, tail = path.rsplit("/", 1)
            return _with_path(page_url, f"{head}/page-{page + 1}/{tail}")
        return None
    return None


def _next_size(page_url: str, path: str, pattern: str, largest: int) -> str | None:
    """These portals list exact sizes, so once one runs out move to the next size up."""
    size = re.search(pattern, path)
    if not size or int(size.group(1)) >= largest:
        return None
    start, end = size.span(1)
    return _with_query(urljoin(page_url, f"{path[:start]}{int(size.group(1)) + 1}{path[end:]}"), {})


def _path_page(url: str, pattern: str) -> tuple[str, int]:
    path = urlsplit(url).path.rstrip("/")
    match = re.search(pattern, path)
    return (re.sub(pattern, "", path), int(match.group(1))) if match else (path, 1)


def _with_path(url: str, path: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def _craigslist_next(page_url: str, first_url: str, rows: list[dict]) -> str | None:
    """Split a full page by price: newest overall, then cheaper half, then dearer half."""
    first, current = _query(first_url), _query(page_url)
    if current == first:
        rents = [row["rent"] for row in rows if row.get("rent")]
        if len(rows) < CRAIGSLIST_FULL_PAGE or not rents:
            return None
        middle = int(median(rents))
        if middle <= int(first.get("min_price") or 0) or middle >= int(first.get("max_price") or 10**9):
            return None
        return _with_query(first_url, {"max_price": middle})
    if current.get("min_price") == first.get("min_price") and current.get("max_price"):
        return _with_query(first_url, {"min_price": int(current["max_price"]) + 1})
    return None


# ---- page parsers ----------------------------------------------------------

def _script_json(html: str, script_id: str) -> dict[str, Any]:
    match = re.search(rf'<script[^>]*\bid="{re.escape(script_id)}"[^>]*>(.*?)</script>', html, re.S)
    if not match:
        return {}
    document = json.loads(match.group(1))
    return document if isinstance(document, dict) else {}


def _coordinates(row: dict, lat: object, lon: object) -> dict:
    lat, lon = base._coerce_number(lat), base._coerce_number(lon)
    if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
        row["lat"], row["lon"] = lat, lon
    return row


def _positive(value: object) -> int | float | None:
    number = base._coerce_number(value)
    return number if number is not None and number > 0 else None


def _flight_text(html: str) -> str:
    """Join the data a Next.js page streams through ``self.__next_f.push`` calls."""
    chunks = []
    for match in re.finditer(r'self\.__next_f\.push\((\[1,".*?"\])\)</script>', html, re.S):
        try:
            chunks.append(json.loads(match.group(1))[1])
        except (json.JSONDecodeError, IndexError):
            continue
    return "".join(chunks)


def _json_after(text: str, pattern: str) -> Iterator[Any]:
    """Decode the JSON value that starts at each match's final character."""
    decoder = json.JSONDecoder()
    for match in re.finditer(pattern, text):
        try:
            yield decoder.raw_decode(text, match.end() - 1)[0]
        except json.JSONDecodeError:
            continue


def _apartmentlist_photo(building: dict) -> str | None:
    """The page gives a picture's id; its image host serves that id at the size asked for."""
    photos = building.get("first_photo")
    first = photos[0] if isinstance(photos, list) and photos else photos
    photo_id = str(first.get("id") or "") if isinstance(first, dict) else ""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", photo_id):
        return None
    return f"https://cdn.apartmentlist.com/image/upload/c_fill,dpr_auto,f_auto,g_center,h_360,q_auto,w_640/{photo_id}.jpg"


def _card_photo(card: base._Node, base_url: str, host: str) -> str | None:
    """The first picture on a card that comes from the site's own photo host, not a logo or an icon."""
    for node in base._nodes(card, lambda node: node.tag in ("img", "amp-img")):
        url = urljoin(base_url, node.attrs.get("src") or node.attrs.get("data-src") or "")
        if urlsplit(url).netloc == host:
            return url.replace("http://", "https://", 1)
    return None


def _parse_apartmentlist(html: str, base_url: str, source: str, observed_at: str) -> list[dict]:
    """One row per building and bedroom count, priced by that size's own unit."""
    flight = _flight_text(html)
    buildings: dict[str, dict] = {}
    for item in _json_after(flight, r'"listing":\{(?="rental_id")'):
        if isinstance(item, dict) and item.get("rental_id") and item.get("slug"):
            buildings.setdefault(str(item["rental_id"]), item)
    units: dict[str, list] = {}
    for table in _json_after(flight, r'\{(?="p\d+":\[\{"unitType")'):
        for rental_id, options in table.items():
            if isinstance(options, list):
                units.setdefault(str(rental_id), options)
    addresses: dict[str, str] = {}
    links = [(m.start(), m.group(1)) for m in re.finditer(r'href="(/[a-z]{2}/[^"/]+/[^"/?#]+)"', html)]
    position = 0
    for match in re.finditer(r"<address[^>]*>(.*?)</address>", html, re.S):
        slug = None
        while position < len(links) and links[position][0] < match.start():
            slug = links[position][1]
            position += 1
        if slug:
            addresses.setdefault(slug, base._text(base._document(match.group(1))))

    rows: list[dict] = []
    for rental_id, building in buildings.items():
        for option in units.get(rental_id) or []:
            kind = str(option.get("unitType") or "")
            beds = 0 if kind.lower() == "studio" else base._coerce_number(kind)
            price = _positive(option.get("price"))
            if beds is None:
                continue
            all_in = option.get("isTotalPrice") is True
            label = base._clean(str(option.get("unitTitle") or ""))
            available = "NOW" if option.get("availableNow") else str(option.get("availableWhen") or "")[:10]
            lease = _positive(option.get("leaseLength"))
            rows.append(base._listing(
                source=source,
                provider_id=f"{rental_id}-{beds}bed",
                url=urljoin(base_url, str(building["slug"])),
                title=base._as_text(building.get("display_name")),
                address=addresses.get(str(building["slug"])),
                unit=None,
                grain="floorplan",
                rent=None if all_in else price,
                total_monthly_cost=price if all_in else None,
                bedrooms=beds,
                bathrooms=base._bed_bath(label)[1],
                available_date=available or None,
                property_type="apartment",
                observed_at=observed_at,
                notes=base._join_notes(
                    f"Price is for the listed {kind.lower()} home" + (f" ({label})" if label else ""),
                    f"{lease}-month lease" if lease else None,
                    "Includes required monthly fees; base rent not reported" if all_in else None,
                ),
                photo_url=_apartmentlist_photo(building),
            ))
    return rows


def _with_street_comma(address: str) -> str:
    """Turn "9 Sample St Round Rock, TX" into "9 Sample St, Round Rock, TX" using known city names."""
    match = re.fullmatch(r"([^,]+), ([A-Z]{2})", address)
    words = match.group(1).split() if match else []
    for size in (3, 2, 1):
        city = " ".join(words[-size:])
        if len(words) > size + 1 and any(
            place[1:3] == ("US", match.group(2)) for place in _places().get(_place_key(city), [])
        ):
            return f"{' '.join(words[:-size])}, {city}, {match.group(2)}"
    return address


def _parse_rentable(html: str, base_url: str, source: str, observed_at: str) -> list[dict]:
    """Building cards. A price range is used only when the card covers one bedroom count."""
    rows: list[dict] = []
    seen: set[str] = set()
    for card in base._nodes(base._document(html), base._has_class("property-tile")):
        match = re.search(r"(\d+)$", card.attrs.get("id", ""))
        link = base._first(card, base._has_class("prop-page-link"))
        if not match or link is None or not link.attrs.get("href"):
            continue
        details = base._text(base._first(card, base._has_class("property-details-section")))
        price_text = base._text(base._first(card, base._has_class("rent-range-item")))
        sizes = [0 if size.lower() == "studio" else int(size)
                 for size in re.findall(r"studio|\d+(?=\s*(?:-|BR\b))", details.split("|")[0], re.I)]
        beds = sizes[0] if sizes and len(set(sizes)) == 1 else None
        prices = [int(value.replace(",", "")) for value in re.findall(r"\d[\d,]*", price_text)]
        per_room = re.search(r"per\s+(?:room|bed|person)", base._text(card), re.I)
        rent = min(prices) if prices and not per_room and (beds is not None or len(set(prices)) == 1) else None
        address = _with_street_comma(base._text(base._first(card, base._has_class("property-address"))))
        text = " ".join(base._text(node) for node in base._nodes(card, base._has_class("property-tile-keyword")))
        available = re.search(r"Available Now|[A-Z][a-z]{2,8}\.? \d{1,2}, \d{4}", details)
        provider_id = f"{match.group(1)}-{beds}bed" if beds is not None else match.group(1)
        if provider_id in seen:
            continue
        seen.add(provider_id)
        title = base._first(card, lambda node: node.tag == "a" and bool(base._text(node))
                            and "contact" not in base._text(node).lower())
        street = base._text(title)
        if address and not re.search(r"\d", address) and re.match(r"\d+(?:-\d+)?[A-Z]?\s+(?!(?:bed|br|bd|bath|room|unit|car)\w*\b)\w", street, re.I):
            address = street if address in street else f"{street}, {address}"  # Many homes carry their street in the title and only the town below it.
        unit = base._extract_unit(address)[1] if beds is not None else None  # Then the ad is for that home, not for a size.
        rows.append(base._listing(
            source=source,
            provider_id=provider_id,
            url=base._canonical_url(base_url, link.attrs["href"]),
            title=base._text(title) or address,
            address=address,
            unit=unit,
            grain="unit" if unit else "floorplan" if beds is not None else "property",
            rent=rent,
            bedrooms=beds,
            bathrooms=None,
            available_date=available.group(0).replace("Available Now", "NOW") if available else None,
            property_type="apartment",
            pets=True if re.search(r"\b(?:dog|cat|pet) friendly\b", text, re.I) else None,
            observed_at=observed_at,
            notes=base._join_notes(
                f"Advertised price: {price_text}" + (" per room" if per_room else "") if price_text else None,
                f"Sizes: {details.split('|')[0].strip()}" if beds is None and details else None,
            ),
            photo_url=_card_photo(card, base_url, "images.rentable.co"),
        ))
    return rows


def _parse_affordablehousing(html: str, base_url: str, source: str, observed_at: str) -> list[dict]:
    """Income-restricted, voucher-friendly, and low-rent homes, one row per card."""
    rows: list[dict] = []
    seen: set[str] = set()
    searched = re.search(r"/(\d)-bed/", urlsplit(base_url).path)
    for card in base._nodes(base._document(html), lambda node: any(
        name.endswith("card--dataholder") for name in base._classes(node)
    )):
        def part(suffix: str) -> str:
            return base._text(base._first(card, lambda node: any(name.endswith(suffix) for name in base._classes(node))))

        link = base._first(card, base._has_class("listing-card--stretched-link"))
        match = re.search(r"-(\d+)/?$", link.attrs.get("href", "")) if link else None
        if not match or match.group(1) in seen:
            continue
        seen.add(match.group(1))
        details, price_text, address = part("card--details"), part("card--price"), part("propertyaddress")
        text = base._text(card)
        size = re.match(r"(studio|\d+)(?:-(\d+))?\s*(?:beds?)?\b", details, re.I)
        low = (0 if size.group(1).lower() == "studio" else int(size.group(1))) if size else None
        single = low is not None and not size.group(2)
        # A building spanning sizes still offers the size this page was searched for.
        beds = low if single else int(searched.group(1)) if searched and size else None
        prices = [int(value.replace(",", "")) for value in re.findall(r"\$([\d,]+)", price_text)]
        price = min(prices) if prices and (single or len(set(prices)) == 1) else None
        all_in = "Total Monthly Price" in text
        baths = re.search(r"\|\s*(\d+(?:\.\d+)?)\s*baths?\b", details)
        area = re.search(r"\|\s*([\d,]+)\s*sqft", details)
        unit = re.fullmatch(r"(.+?), ([^,]{1,12}), ([^,]+, [A-Z]{2} \d{5})", address)
        months, concession = base._extract_concession(text)
        whole = card  # the badges sit beside this block, inside the same <article>
        while whole.tag != "article" and whole.parent is not None:
            whole = whole.parent
        whole = whole if whole.tag == "article" else card
        badges = base._text(whole)
        voucher = re.search(r"section 8[^|]{0,12}(?:welcome|ok|accepted)", text, re.I)
        experienced = base._first(whole, base._has_class("ic--go8--badge"))
        rows.append(base._listing(
            source=source,
            provider_id=match.group(1),
            url=base._canonical_url(base_url, link.attrs["href"]),
            title=address or None,
            address=f"{unit.group(1)}, {unit.group(3)}" if unit else address,
            unit=unit.group(2) if unit and single else None,
            grain="unit" if single and len(set(prices)) == 1 else "floorplan" if single else "property",
            rent=None if all_in else price,
            total_monthly_cost=price if all_in else None,
            bedrooms=beds,
            bathrooms=base._number(baths.group(1)) if baths else None,
            sqft=base._number(area.group(1).replace(",", "")) if area and single else None,
            available_date="NOW" if "Available Now" in text else None,
            property_type=details.rsplit("|", 1)[-1].strip().lower() or None if "|" in details else None,
            observed_at=observed_at,
            notes=base._join_notes(
                f"Advertised price {price_text} covers {details.split('|')[0].strip()}" if price is None and prices else None,
                "Includes required monthly fees; base rent not reported" if all_in and price else None,
                "Listing says Section 8 vouchers are welcome" if voucher
                else "The owner has rented to Section 8 voucher holders before" if experienced else None,
            ),
            concession_months=months,
            concession_text=concession,
            photo_url=_card_photo(whole, base_url, "photouploader.affordablehousing.com"),
        ))
        if re.search(r"\bWaiting List\b", badges):
            base._tag(rows[-1], "Waiting list", "The site shows a waiting list for this home, not an open one")
        if re.search(r"\bIncome Restricted\b", badges):
            base._tag(rows[-1], "Income-restricted",
                      "The site marks this home Income Restricted: a household earning over its limit cannot rent it. Ask for the limit")
    return rows


def _rightmove_results(html: str) -> dict[str, Any]:
    props = _script_json(html, "__NEXT_DATA__").get("props") or {}
    return (props.get("pageProps") or {}).get("searchResults") or {}


def _parse_rightmove(html: str, base_url: str, source: str, observed_at: str) -> list[dict]:
    rows: list[dict] = []
    seen: set[str] = set()
    monthly = {"monthly": 1, "weekly": 52 / 12, "yearly": 1 / 12, "quarterly": 1 / 3}
    for item in _rightmove_results(html).get("properties") or []:
        provider_id = str(item.get("id") or "")
        if not provider_id or provider_id in seen or item.get("commercial"):
            continue
        seen.add(provider_id)
        price = item.get("price") or {}
        amount, frequency = _positive(price.get("amount")), str(price.get("frequency") or "")
        rent = round(amount * monthly[frequency]) if amount and frequency in monthly else None
        size = re.search(r"([\d,]+)\s*sq", str(item.get("displaySize") or ""))
        summary = base._clean(str(item.get("summary") or ""))
        kind = base._as_text(item.get("propertySubType"))
        room = bool(re.search(r"house share|flat share|\broom\b", f"{kind} {item.get('propertyTypeFullDescription')}", re.I))
        row = base._listing(
            source=source,
            provider_id=provider_id,
            url=base._canonical_url(base_url, f"/properties/{provider_id}"),
            title=base._as_text(item.get("propertyTypeFullDescription")) or kind,
            address=base._as_text(item.get("displayAddress")),
            unit=None,
            grain="unknown" if room else "unit",
            rent=rent,
            bedrooms=base._coerce_number(item.get("bedrooms")),
            bathrooms=_positive(item.get("bathrooms")),
            sqft=_positive(size.group(1)) if size else None,
            available_date=str(item.get("letAvailableDate") or "")[:10] or None,
            property_type=kind.lower() if kind else None,
            observed_at=observed_at,
            notes=base._join_notes(
                "Room in a shared home" if room else None,
                f"Advertised as £{amount} {frequency}; shown per month" if amount and frequency != "monthly" else None,
                summary[:300] or None,
            ),
        )
        place = item.get("location") or {}
        rows.append(_coordinates(row, place.get("latitude"), place.get("longitude")))
    return rows


def _kijiji_state(html: str) -> dict[str, Any]:
    props = _script_json(html, "__NEXT_DATA__").get("props") or {}
    return (props.get("pageProps") or {}).get("__APOLLO_STATE__") or {}


def _kijiji_results(html: str) -> dict[str, Any]:
    root = _kijiji_state(html).get("ROOT_QUERY") or {}
    return next((v for k, v in root.items() if k.startswith("searchResultsPage") and isinstance(v, dict)), {})


def _parse_kijiji(html: str, base_url: str, source: str, observed_at: str) -> list[dict]:
    rows: list[dict] = []
    for key, item in _kijiji_state(html).items():
        if not key.startswith("RealEstateListing:") or not item.get("url"):
            continue
        facts = {a.get("canonicalName"): (a.get("canonicalValues") or [None])[0]
                 for a in (item.get("attributes") or {}).get("all") or []}
        price = item.get("price") or {}
        cents = _positive(price.get("amount")) if price.get("type") == "FIXED" else None
        rent = cents / 100 if cents and cents >= 10_000 else None  # "$1" means "ask me"
        beds = base._coerce_number(facts.get("numberbedrooms"))
        den = beds is not None and beds % 1 == 0.5
        baths = _positive(facts.get("numberbathrooms"))
        flags = {"1": True, "0": False}
        place = item.get("location") or {}
        spots = base._coerce_number(facts.get("numberparkingspots"))
        description = base._clean(str(item.get("description") or ""))
        kind = base._as_text(facts.get("unittype"))
        months, concession = base._extract_concession(f"{item.get('title')} {description}")
        row = base._listing(
            source=source,
            provider_id=str(item.get("id")),
            url=base._canonical_url(base_url, str(item["url"])),
            title=base._as_text(item.get("title")),
            address=base._as_text(place.get("address")) or base._as_text(place.get("name")),
            unit=None,
            grain="unit",
            rent=int(rent) if rent and rent.is_integer() else rent,
            bedrooms=int(beds) if beds is not None else None,
            bathrooms=baths / 10 if baths else None,
            sqft=_positive(facts.get("areainfeet")),
            available_date=str(facts.get("dateavailable") or "")[:10] or None,
            property_type=None if kind in (None, "Not Available") else kind,
            pets=flags.get(str(facts.get("petsallowed"))),
            parking=spots > 0 if spots is not None else None,
            observed_at=observed_at,
            notes=base._join_notes("Plus a den" if den else None, description[:300] or None),
            concession_months=months,
            concession_text=concession,
        )
        point = place.get("coordinates") or {}
        rows.append(_coordinates(row, point.get("latitude"), point.get("longitude")))
    return rows


def parse(adapter: str, html: str, base_url: str, source: str, observed_at: str) -> list[dict]:
    return {
        "zumper": feeds.parse_zumper,
        "domu": feeds.parse_domu,
        "apartmentlist": _parse_apartmentlist,
        "rentable": _parse_rentable,
        "affordablehousing": _parse_affordablehousing,
        "rightmove": _parse_rightmove,
        "kijiji": _parse_kijiji,
    }[adapter](html, base_url, source, observed_at)


def explicit_empty(adapter: str, html: str) -> bool:
    """True only when the page itself says there are no results."""
    if adapter in ("zumper", "domu"):
        return feeds.explicit_empty(adapter, html)
    if adapter == "rightmove":
        return str(_rightmove_results(html).get("resultCount")) == "0"
    if adapter == "kijiji":
        return (_kijiji_results(html).get("pagination") or {}).get("totalCount") == 0
    if adapter == "apartmentlist":
        return bool(re.search(r'\\?"totalCount\\?":0\b', html))
    if adapter == "affordablehousing":
        return bool(re.search(r"(?<![\d,])0 (?:Rental|Propert|Result)", html))
    return False


# ---- coordinates -----------------------------------------------------------

def locate_us_rows(rows: list[dict], *, timeout: float = 40) -> int:
    """Fill missing coordinates from full US street addresses in one Census request."""
    pending: dict[tuple[str, str, str, str], list[dict]] = {}
    for row in rows:
        match = re.fullmatch(r"(\d.*?),\s*([^,]+),\s*([A-Z]{2})\s*(\d{5})?(?:-\d{4})?", str(row.get("address") or ""))
        if row.get("lat") is None and match:
            street, *rest = (part or "" for part in match.groups())
            street = re.sub(r",?\s*(?:\b(?:apt|unit|ste|suite)\b|#).*$", "", street, flags=re.I)
            pending.setdefault((street, *rest), []).append(row)
    if not pending:
        return 0
    keys = list(pending)
    table = io.StringIO()
    csv.writer(table).writerows([index, *key] for index, key in enumerate(keys))
    boundary = uuid.uuid4().hex
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="benchmark"\r\n\r\nPublic_AR_Current\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="addressFile"; filename="addresses.csv"\r\n'
        f"Content-Type: text/csv\r\n\r\n{table.getvalue()}\r\n--{boundary}--\r\n"
    ).encode("utf-8")
    call = request.Request(CENSUS_BATCH, data=body, headers={
        "User-Agent": base.USER_AGENT, "Content-Type": f"multipart/form-data; boundary={boundary}",
    })
    answer = ""
    for _ in range(2):  # the service sometimes stalls, then answers in a second or two
        try:
            with request.urlopen(call, timeout=timeout) as response:
                answer = response.read(base.MAX_PAGE_BYTES).decode("utf-8", errors="replace")
            break
        except (error.URLError, TimeoutError, OSError):
            continue
    located = 0
    for record in csv.reader(io.StringIO(answer)):
        if len(record) < 6 or record[2] != "Match" or not record[0].isdigit() or int(record[0]) >= len(keys):
            continue
        lon, _, lat = record[5].partition(",")
        for row in pending[keys[int(record[0])]]:
            _coordinates(row, lat, lon)
            located += row["lat"] is not None
    return located


# ---- income limits ----------------------------------------------------------

_STREET_NOISE = {"st", "street", "ave", "av", "avenue", "rd", "road", "ln", "lane", "blvd", "boulevard", "dr", "drive", "way", "ct",
                 "court", "pl", "place", "ter", "terrace", "pkwy", "parkway", "hwy", "highway", "cir", "circle", "trl", "trail"}
_DIRECTIONS = {"n": "n", "north": "n", "s": "s", "south": "s", "e": "e", "east": "e", "w": "w", "west": "w"}


def _street_key(address: object) -> tuple[str, str, str] | None:
    """House number, street name and direction, so "1638 East 2nd Street" matches "1638 E 2nd St"."""
    text = re.sub(r"\b(?:martin luther king|m\.? ?l\.? ?k\.?)\b\.?(?: jr\b\.?| junior\b)?", "mlk", str(address or "").split(",")[0].lower())
    match = re.match(r"(\d+)(?:-\d+)?\s+(.+)", re.sub(r"\s+(?:apt|unit|ste|suite|#).*$", "", text))
    if not match:
        return None
    words = re.findall(r"[a-z0-9]+", match.group(2))
    name = [word for word in words if word not in _STREET_NOISE and word not in _DIRECTIONS and word != "jr"]
    return (match.group(1), " ".join(name), "".join(_DIRECTIONS[w] for w in words if w in _DIRECTIONS)) if name else None


@lru_cache(maxsize=8)
def _tax_credit_homes(lat: float, lon: float) -> tuple[dict, ...]:
    """HUD's low-income housing tax credit projects around a city. Only the area is sent, never an address."""
    found: list[dict] = []
    for page in range(3):
        query = urlencode({
            "where": "1=1", "geometry": f"{lon - .5:.1f},{lat - .4:.1f},{lon + .5:.1f},{lat + .4:.1f}",
            "geometryType": "esriGeometryEnvelope", "inSR": 4326, "outSR": 4326, "f": "json",
            "outFields": "PROJECT,PROJ_ADD,STD_ADDR,N_UNITS,LI_UNITS,NONPROG", "orderByFields": "OBJECTID",
            "resultOffset": page * 2000, "resultRecordCount": 2000,
        })
        try:
            call = request.Request(f"{HUD_TAX_CREDIT}?{query}", headers={"User-Agent": base.USER_AGENT})
            with request.urlopen(call, timeout=20) as response:
                answer = json.loads(response.read(base.MAX_PAGE_BYTES))
        except (error.URLError, TimeoutError, OSError, ValueError):
            break
        found += [{**item.get("attributes", {}), **(item.get("geometry") or {})} for item in answer.get("features") or []]
        if not answer.get("exceededTransferLimit"):
            break
    return tuple(found)


def mark_income_limits(rows: list[dict]) -> int:
    """Tag homes at an address HUD lists as income-limited, because the ads themselves often leave it out."""
    placed = [row for row in rows if row.get("lat") is not None and _street_key(row.get("address"))
              and re.search(r", (?!AB|BC|MB|N[BLST]|ON|PE|QC|SK|YT)[A-Z]{2}(?: \d{5}(?:-\d{4})?)?$", str(row["address"]))]
    if not placed:
        return 0
    lat, lon = (round(median(row[axis] for row in placed), 1) for axis in ("lat", "lon"))
    projects: dict[tuple[str, str], list[tuple]] = {}
    for item in _tax_credit_homes(lat, lon):
        key = _street_key(item.get("STD_ADDR")) or _street_key(item.get("PROJ_ADD"))
        if key and item.get("y") is not None and str(item.get("NONPROG") or "") != "1":
            projects.setdefault(key[:2], []).append((key[2], item))
    marked = 0
    for row in placed:
        number, street, direction = _street_key(row["address"])
        for toward, item in projects.get((number, street), []):
            if toward and direction and toward != direction or distance_km(row["lat"], row["lon"], item["y"], item["x"]) > 1.5:
                continue
            total, limited = _positive(item.get("N_UNITS")), _positive(item.get("LI_UNITS"))
            name = str(item.get("PROJECT") or "").strip().title()
            count = f"{limited} of its {total} homes have" if total and limited and limited <= total else "some or all of its homes have"
            note = (f"HUD lists this address as low-income tax-credit housing ({name}): {count} income limits. "
                    "Ask what a household your size may earn")
            if total and limited and limited < total / 2:
                row["notes"] = base._join_notes(note, row.get("notes"))
            else:
                base._tag(row, "Income-restricted", note)
                marked += 1
            break
    return marked


# ---- automatic sources -----------------------------------------------------

@lru_cache(maxsize=2)
def _table(name: str) -> list[list]:
    path = importlib.resources.files("housing").joinpath("cities", f"{name}.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _nearest(rows: list[list], lat: float, lon: float, limit_km: float) -> list | None:
    best = min(rows, key=lambda row: distance_km(lat, lon, row[-2], row[-1]), default=None)
    return best if best and distance_km(lat, lon, best[-2], best[-1]) <= limit_km else None


def _source(adapter: str, slug: str, name: str, url: str, note: str, pages: int, listings: int) -> dict:
    return {
        "id": f"{adapter}-{slug}", "name": name, "adapter": adapter, "url": url, "enabled": True,
        "catalog_source": True, "permission_note": note, "max_pages": pages, "max_listings": listings,
        "max_requests": min(base.MAX_REQUESTS, pages + 5), "search": {},
    }


def automatic_sources(city: str) -> list[dict]:
    """Ready-to-run sources for a city, from bundled place data and no network."""
    meta = resolve_city_meta(city)
    if not meta["matched"] or not meta["name"]:
        return []
    name, country, region = meta["name"], meta["country"], meta["region"]
    slug, sources = _slug(name), []
    public = "Public search pages read without an account; use at your own risk under the site's terms."
    if meta["lat"] is not None:
        reach = 320 if country in ("US", "CA") else 100
        areas = [area for area in _table("craigslist") if area[1] == country]
        area = _nearest(areas, meta["lat"], meta["lon"], reach)
        if area:
            query = urlencode({
                "cat": "apa", "availabilityMode": 0, "lat": meta["lat"], "lon": meta["lon"],
                "search_distance": CRAIGSLIST_RADIUS_MILES,
            })
            sources.append(_source("craigslist", area[0], f"Craigslist {name} apartments",
                                   f"https://www.craigslist.org/search/area/{quote(area[0])}?{query}", public, 3, 1000))
            if country == "US" and region:
                sources[-1]["city_page"] = f"https://www.craigslist.org/search/city/{slug}-{region.lower()}?cat=apa"
    if country == "US" and region:
        state = region.lower()
        slug = re.sub(r"\bsaint\b", "st", slug)  # both portals file Saint Paul under st-paul
        sources.append(_source("apartmentlist", f"{slug}-{state}", f"Apartment List {name}",
                               f"https://www.apartmentlist.com/{state}/{slug}",
                               public + " Street addresses are placed with the US Census geocoder.", 10, 1000))
        sources.append(_source("rentable", f"{slug}-{state}", f"Rentable {name}",
                               f"https://www.rentable.co/{slug}-{state}",
                               public + " Street addresses are placed with the US Census geocoder.", 5, 500))
        sources.append(_source("affordablehousing", f"{slug}-{state}", f"AffordableHousing.com {name}",
                               f"https://www.affordablehousing.com/{slug}-{state}/",
                               public + " Street addresses are placed with the US Census geocoder.", 5, 500))
        sources.append(_source("zumper", f"{slug}-{state}", f"Zumper {name}",
                               f"https://www.zumper.com/apartments-for-rent/{slug}-{state}", public, 40, 1500))
        if (name, region) == ("Chicago", "IL"):
            sources.append(_source("domu", "chicago-il", "Domu Chicago", "https://www.domu.com/chicago-il/apartments", public, 30, 5000))
    if country == "GB":
        sources.append(_source("rightmove", slug, f"Rightmove {name}",
                               f"https://www.rightmove.co.uk/property-to-rent/{quote(name.strip().title().replace(' ', '-'))}.html",
                               public + " Rightmove's terms restrict automated and third-party use.", 10, 500))
    if country == "CA" and meta["lat"] is not None:
        place = _nearest(_table("kijiji"), meta["lat"], meta["lon"], 100)
        if place:
            sources.append(_source("kijiji", place[0], f"Kijiji {name}",
                                   f"https://www.kijiji.ca/b-apartments-condos/{place[0]}/c37l{place[1]}", public, 10, 500))
    return sources


__all__ = ["PORTAL_ADAPTERS", "automatic_sources", "browser_pages", "browser_search", "explicit_empty", "locate_us_rows", "mark_income_limits", "next_url", "parse", "search_url"]
