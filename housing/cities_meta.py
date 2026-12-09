"""Lightweight city metadata (timezone, currency, country, center) with zero API keys."""

from __future__ import annotations

import re

# Built-in defaults for common cities so `goldblum setup --city <City>` immediately
# selects the right timezone, currency, and map center offline.
_CITY_DEFAULTS: dict[str, dict] = {
    # United States
    "chicago": {"timezone": "America/Chicago", "currency": "USD", "country": "US", "lat": 41.8781, "lon": -87.6298},
    "new york": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 40.7128, "lon": -74.0060},
    "nyc": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 40.7128, "lon": -74.0060},
    "brooklyn": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 40.6782, "lon": -73.9442},
    "boston": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 42.3601, "lon": -71.0589},
    "philadelphia": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 39.9526, "lon": -75.1652},
    "washington": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 38.9072, "lon": -77.0369},
    "washington dc": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 38.9072, "lon": -77.0369},
    "atlanta": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 33.7490, "lon": -84.3880},
    "miami": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 25.7617, "lon": -80.1918},
    "austin": {"timezone": "America/Chicago", "currency": "USD", "country": "US", "lat": 30.2672, "lon": -97.7431},
    "dallas": {"timezone": "America/Chicago", "currency": "USD", "country": "US", "lat": 32.7767, "lon": -96.7970},
    "houston": {"timezone": "America/Chicago", "currency": "USD", "country": "US", "lat": 29.7604, "lon": -95.3698},
    "minneapolis": {"timezone": "America/Chicago", "currency": "USD", "country": "US", "lat": 44.9778, "lon": -93.2650},
    "nashville": {"timezone": "America/Chicago", "currency": "USD", "country": "US", "lat": 36.1627, "lon": -86.7816},
    "new orleans": {"timezone": "America/Chicago", "currency": "USD", "country": "US", "lat": 29.9511, "lon": -90.0715},
    "st louis": {"timezone": "America/Chicago", "currency": "USD", "country": "US", "lat": 38.6270, "lon": -90.1994},
    "bloomington": {"timezone": "America/Indiana/Indianapolis", "currency": "USD", "country": "US", "lat": 39.1653, "lon": -86.5264},
    "indianapolis": {"timezone": "America/Indiana/Indianapolis", "currency": "USD", "country": "US", "lat": 39.7684, "lon": -86.1581},
    "denver": {"timezone": "America/Denver", "currency": "USD", "country": "US", "lat": 39.7392, "lon": -104.9903},
    "salt lake city": {"timezone": "America/Denver", "currency": "USD", "country": "US", "lat": 40.7608, "lon": -111.8910},
    "phoenix": {"timezone": "America/Phoenix", "currency": "USD", "country": "US", "lat": 33.4484, "lon": -112.0740},
    "seattle": {"timezone": "America/Los_Angeles", "currency": "USD", "country": "US", "lat": 47.6062, "lon": -122.3321},
    "portland": {"timezone": "America/Los_Angeles", "currency": "USD", "country": "US", "lat": 45.5152, "lon": -122.6784},
    "san francisco": {"timezone": "America/Los_Angeles", "currency": "USD", "country": "US", "lat": 37.7749, "lon": -122.4194},
    "oakland": {"timezone": "America/Los_Angeles", "currency": "USD", "country": "US", "lat": 37.8044, "lon": -122.2712},
    "los angeles": {"timezone": "America/Los_Angeles", "currency": "USD", "country": "US", "lat": 34.0522, "lon": -118.2437},
    "san diego": {"timezone": "America/Los_Angeles", "currency": "USD", "country": "US", "lat": 32.7157, "lon": -117.1611},
    "madison": {"timezone": "America/Chicago", "currency": "USD", "country": "US", "lat": 43.0731, "lon": -89.4012},
    "milwaukee": {"timezone": "America/Chicago", "currency": "USD", "country": "US", "lat": 43.0389, "lon": -87.9065},
    "pittsburgh": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 40.4406, "lon": -79.9959},
    "detroit": {"timezone": "America/Detroit", "currency": "USD", "country": "US", "lat": 42.3314, "lon": -83.0458},
    "raleigh": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 35.7796, "lon": -78.6382},
    "charlotte": {"timezone": "America/New_York", "currency": "USD", "country": "US", "lat": 35.2271, "lon": -80.8431},
    # Canada
    "toronto": {"timezone": "America/Toronto", "currency": "CAD", "country": "CA", "lat": 43.6532, "lon": -79.3832},
    "montreal": {"timezone": "America/Toronto", "currency": "CAD", "country": "CA", "lat": 45.5017, "lon": -73.5673},
    "vancouver": {"timezone": "America/Vancouver", "currency": "CAD", "country": "CA", "lat": 49.2827, "lon": -123.1207},
    "ottawa": {"timezone": "America/Toronto", "currency": "CAD", "country": "CA", "lat": 45.4215, "lon": -75.6972},
    "calgary": {"timezone": "America/Edmonton", "currency": "CAD", "country": "CA", "lat": 51.0447, "lon": -114.0719},
    # Europe
    "london": {"timezone": "Europe/London", "currency": "GBP", "country": "GB", "lat": 51.5072, "lon": -0.1276},
    "manchester": {"timezone": "Europe/London", "currency": "GBP", "country": "GB", "lat": 53.4808, "lon": -2.2426},
    "edinburgh": {"timezone": "Europe/London", "currency": "GBP", "country": "GB", "lat": 55.9533, "lon": -3.1883},
    "dublin": {"timezone": "Europe/Dublin", "currency": "EUR", "country": "IE", "lat": 53.3498, "lon": -6.2603},
    "berlin": {"timezone": "Europe/Berlin", "currency": "EUR", "country": "DE", "lat": 52.5200, "lon": 13.4050},
    "munich": {"timezone": "Europe/Berlin", "currency": "EUR", "country": "DE", "lat": 48.1351, "lon": 11.5820},
    "hamburg": {"timezone": "Europe/Berlin", "currency": "EUR", "country": "DE", "lat": 53.5511, "lon": 9.9937},
    "paris": {"timezone": "Europe/Paris", "currency": "EUR", "country": "FR", "lat": 48.8566, "lon": 2.3522},
    "lyon": {"timezone": "Europe/Paris", "currency": "EUR", "country": "FR", "lat": 45.7640, "lon": 4.8357},
    "amsterdam": {"timezone": "Europe/Amsterdam", "currency": "EUR", "country": "NL", "lat": 52.3676, "lon": 4.9041},
    "madrid": {"timezone": "Europe/Madrid", "currency": "EUR", "country": "ES", "lat": 40.4168, "lon": -3.7038},
    "barcelona": {"timezone": "Europe/Madrid", "currency": "EUR", "country": "ES", "lat": 41.3874, "lon": 2.1686},
    "lisbon": {"timezone": "Europe/Lisbon", "currency": "EUR", "country": "PT", "lat": 38.7223, "lon": -9.1393},
    "rome": {"timezone": "Europe/Rome", "currency": "EUR", "country": "IT", "lat": 41.9028, "lon": 12.4964},
    "milan": {"timezone": "Europe/Rome", "currency": "EUR", "country": "IT", "lat": 45.4642, "lon": 9.1900},
    "vienna": {"timezone": "Europe/Vienna", "currency": "EUR", "country": "AT", "lat": 48.2082, "lon": 16.3738},
    "zurich": {"timezone": "Europe/Zurich", "currency": "CHF", "country": "CH", "lat": 47.3769, "lon": 8.5417},
    "stockholm": {"timezone": "Europe/Stockholm", "currency": "SEK", "country": "SE", "lat": 59.3293, "lon": 18.0686},
    "copenhagen": {"timezone": "Europe/Copenhagen", "currency": "DKK", "country": "DK", "lat": 55.6761, "lon": 12.5683},
    "oslo": {"timezone": "Europe/Oslo", "currency": "NOK", "country": "NO", "lat": 59.9139, "lon": 10.7522},
    # Asia-Pacific & Latin America
    "tokyo": {"timezone": "Asia/Tokyo", "currency": "JPY", "country": "JP", "lat": 35.6762, "lon": 139.6503},
    "seoul": {"timezone": "Asia/Seoul", "currency": "KRW", "country": "KR", "lat": 37.5665, "lon": 126.9780},
    "singapore": {"timezone": "Asia/Singapore", "currency": "SGD", "country": "SG", "lat": 1.3521, "lon": 103.8198},
    "sydney": {"timezone": "Australia/Sydney", "currency": "AUD", "country": "AU", "lat": -33.8688, "lon": 151.2093},
    "melbourne": {"timezone": "Australia/Melbourne", "currency": "AUD", "country": "AU", "lat": -37.8136, "lon": 144.9631},
    "auckland": {"timezone": "Pacific/Auckland", "currency": "NZD", "country": "NZ", "lat": -36.8509, "lon": 174.7645},
    "mexico city": {"timezone": "America/Mexico_City", "currency": "MXN", "country": "MX", "lat": 19.4326, "lon": -99.1332},
}

_US_STATE_TZ: dict[str, str] = {
    "ny": "America/New_York", "ma": "America/New_York", "pa": "America/New_York",
    "dc": "America/New_York", "va": "America/New_York", "md": "America/New_York",
    "nc": "America/New_York", "sc": "America/New_York", "ga": "America/New_York",
    "fl": "America/New_York", "oh": "America/New_York", "mi": "America/Detroit",
    "nj": "America/New_York", "ct": "America/New_York", "ri": "America/New_York",
    "vt": "America/New_York", "nh": "America/New_York", "me": "America/New_York",
    "de": "America/New_York", "wv": "America/New_York", "ky": "America/New_York",
    "in": "America/Indiana/Indianapolis",
    "il": "America/Chicago", "tx": "America/Chicago", "mn": "America/Chicago",
    "wi": "America/Chicago", "mo": "America/Chicago", "ia": "America/Chicago",
    "ks": "America/Chicago", "ne": "America/Chicago", "ok": "America/Chicago",
    "ar": "America/Chicago", "la": "America/Chicago", "ms": "America/Chicago",
    "al": "America/Chicago", "tn": "America/Chicago", "nd": "America/Chicago",
    "sd": "America/Chicago",
    "co": "America/Denver", "ut": "America/Denver", "nm": "America/Denver",
    "wy": "America/Denver", "mt": "America/Denver", "id": "America/Boise",
    "az": "America/Phoenix",
    "ca": "America/Los_Angeles", "wa": "America/Los_Angeles", "or": "America/Los_Angeles",
    "nv": "America/Los_Angeles",
    "ak": "America/Anchorage", "hi": "Pacific/Honolulu",
}

_COUNTRY_HINTS: dict[str, tuple[str, str, str]] = {
    "uk": ("Europe/London", "GBP", "GB"),
    "united kingdom": ("Europe/London", "GBP", "GB"),
    "england": ("Europe/London", "GBP", "GB"),
    "scotland": ("Europe/London", "GBP", "GB"),
    "canada": ("America/Toronto", "CAD", "CA"),
    "germany": ("Europe/Berlin", "EUR", "DE"),
    "deutschland": ("Europe/Berlin", "EUR", "DE"),
    "france": ("Europe/Paris", "EUR", "FR"),
    "spain": ("Europe/Madrid", "EUR", "ES"),
    "italy": ("Europe/Rome", "EUR", "IT"),
    "netherlands": ("Europe/Amsterdam", "EUR", "NL"),
    "ireland": ("Europe/Dublin", "EUR", "IE"),
    "portugal": ("Europe/Lisbon", "EUR", "PT"),
    "austria": ("Europe/Vienna", "EUR", "AT"),
    "switzerland": ("Europe/Zurich", "CHF", "CH"),
    "australia": ("Australia/Sydney", "AUD", "AU"),
    "japan": ("Asia/Tokyo", "JPY", "JP"),
    "mexico": ("America/Mexico_City", "MXN", "MX"),
    "usa": ("America/New_York", "USD", "US"),
    "united states": ("America/New_York", "USD", "US"),
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def resolve_city_meta(city: str | None) -> dict:
    """Resolve timezone, currency, country, and optional center for a city string.

    Returns ``matched: False`` when the city is not in the built-in table so
    callers know to ask the user or geocode it rather than silently assuming Chicago.
    """
    if not city or not isinstance(city, str) or not city.strip():
        return {"timezone": "UTC", "currency": "USD", "country": None, "lat": None, "lon": None, "matched": False}

    raw = city.strip()
    parts = [_norm(part) for part in raw.split(",") if _norm(part)]
    full = _norm(raw)

    # Exact match on full normalized name or first comma segment (e.g. "London, UK" -> "london")
    for candidate in (full, parts[0] if parts else ""):
        if candidate in _CITY_DEFAULTS:
            return {**_CITY_DEFAULTS[candidate], "matched": True}

    # Check if second/last part is a US state abbreviation
    for part in parts[1:]:
        if part in _US_STATE_TZ:
            return {
                "timezone": _US_STATE_TZ[part],
                "currency": "USD",
                "country": "US",
                "lat": None,
                "lon": None,
                "matched": True,
            }
        if part in _COUNTRY_HINTS:
            tz, curr, country = _COUNTRY_HINTS[part]
            return {"timezone": tz, "currency": curr, "country": country, "lat": None, "lon": None, "matched": True}

    # Substring city check (e.g. "Chicago USA" or "Greater London")
    for key, info in _CITY_DEFAULTS.items():
        if re.search(rf"\b{re.escape(key)}\b", full):
            return {**info, "matched": True}

    return {"timezone": "UTC", "currency": "USD", "country": None, "lat": None, "lon": None, "matched": False}


def is_us_city(city: str | None, currency: str | None = None) -> bool:
    meta = resolve_city_meta(city)
    if meta["country"] == "US":
        return True
    if meta["country"] is not None:
        return False
    return (currency or "").upper() == "USD"


__all__ = ["is_us_city", "resolve_city_meta"]
