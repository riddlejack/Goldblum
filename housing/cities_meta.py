"""Offline city metadata (timezone, currency, country, region, center) with zero API keys.

Place data: GeoNames (geonames.org), CC BY 4.0. Rebuild with housing/cities/build_data.py.
"""

from __future__ import annotations

from functools import lru_cache
import gzip
import importlib.resources
import math
import re
import unicodedata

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


# Currency for each country that has a city in places.tsv.gz.
_CURRENCY_COUNTRIES = (
    "AED:AE AFN:AF ALL:AL AMD:AM AOA:AO ARS:AR AUD:AU,KI AWG:AW AZN:AZ BAM:BA BBD:BB BDT:BD BGN:BG BHD:BH "
    "BIF:BI BND:BN BOB:BO BRL:BR BSD:BS BTN:BT BWP:BW BYN:BY BZD:BZ CAD:CA CDF:CD CHF:CH CLP:CL CNY:CN "
    "COP:CO CRC:CR CUP:CU CVE:CV CZK:CZ DJF:DJ DKK:DK DOP:DO DZD:DZ EGP:EG ERN:ER ETB:ET "
    "EUR:AT,BE,CY,DE,EE,ES,FI,FR,GF,GP,GR,HR,IE,IT,XK,LT,LU,LV,MC,ME,MQ,MT,NL,PT,RE,SI,SK,YT FJD:FJ "
    "GBP:GB,IM,JE GEL:GE GHS:GH GIP:GI GMD:GM GNF:GN GTQ:GT GYD:GY HKD:HK HNL:HN HTG:HT HUF:HU IDR:ID "
    "ILS:IL,PS INR:IN IQD:IQ IRR:IR ISK:IS JMD:JM JOD:JO JPY:JP KES:KE KGS:KG KHR:KH KMF:KM KPW:KP KRW:KR "
    "KWD:KW KYD:KY KZT:KZ LAK:LA LBP:LB LKR:LK LRD:LR LSL:LS LYD:LY MAD:EH,MA MDL:MD MGA:MG MKD:MK MMK:MM "
    "MNT:MN MOP:MO MRU:MR MUR:MU MVR:MV MWK:MW MXN:MX MYR:MY MZN:MZ NAD:NA NGN:NG NIO:NI NOK:NO NPR:NP "
    "NZD:NZ OMR:OM PAB:PA PEN:PE PGK:PG PHP:PH PKR:PK PLN:PL PYG:PY QAR:QA RON:RO RSD:RS RUB:RU RWF:RW "
    "SAR:SA SBD:SB SDG:SD SEK:SE SGD:SG SLE:SL SOS:SO SRD:SR SSP:SS STN:ST SYP:SY SZL:SZ THB:TH TJS:TJ "
    "TMT:TM TND:TN TRY:TR TTD:TT TWD:TW TZS:TZ UAH:UA UGX:UG USD:EC,GU,MH,MP,PR,SV,TL,US,VI UYU:UY UZS:UZ "
    "VES:VE VND:VN VUV:VU WST:WS XAF:CF,CG,CM,GA,GQ,TD XCD:AG,LC XCG:CW XOF:BF,BJ,CI,GW,ML,NE,SN,TG "
    "XPF:NC,PF YER:YE ZAR:ZA ZMW:ZM ZWG:ZW "
)
_CURRENCY_BY_COUNTRY = {
    country: entry.split(":")[0]
    for entry in _CURRENCY_COUNTRIES.split()
    for country in entry.split(":")[1].split(",")
}

_US_STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO",
    "connecticut": "CT", "delaware": "DE", "district of columbia": "DC", "florida": "FL", "georgia": "GA",
    "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD", "massachusetts": "MA",
    "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO", "montana": "MT",
    "nebraska": "NE", "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM",
    "new york": "NY", "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA",
    "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
}
_CA_PROVINCES = {
    "alberta": "AB", "british columbia": "BC", "manitoba": "MB", "new brunswick": "NB",
    "newfoundland": "NL", "newfoundland and labrador": "NL", "nova scotia": "NS", "ontario": "ON",
    "prince edward island": "PE", "quebec": "QC", "saskatchewan": "SK", "yukon": "YT",
    "northwest territories": "NT", "nunavut": "NU",
}
_GB_NATIONS = {"england": "ENG", "scotland": "SCT", "wales": "WLS", "northern ireland": "NIR"}
_COUNTRY_CODES = {"us": "US", "usa": "US", "u s": "US", "u s a": "US", "gb": "GB", "great britain": "GB", "nz": "NZ", "new zealand": "NZ"}
_CITY_ALIASES = {
    "nyc": "new york city", "new york": "new york city", "la": "los angeles", "sf": "san francisco",
    "dc": "washington", "washington dc": "washington", "philly": "philadelphia", "quebec city": "quebec",
}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(char for char in text if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _place_key(text: str) -> str:
    key = _norm(text)
    key = _CITY_ALIASES.get(key, key)
    return re.sub(r"\bst\b", "saint", key)


@lru_cache(maxsize=1)
def _places() -> dict[str, list[tuple]]:
    """Name -> places (largest first) from the bundled GeoNames extract."""
    data = importlib.resources.files("housing").joinpath("cities", "places.tsv.gz").read_bytes()
    header, *lines = gzip.decompress(data).decode("utf-8").split("\n")
    zones = header.split("\t")
    index: dict[str, list[tuple]] = {}
    for line in lines:
        name, country, region, lat, lon, zone = line.split("\t")
        index.setdefault(_place_key(name), []).append((name, country, region, float(lat), float(lon), zones[int(zone)]))
    return index


def _qualifiers(text: str) -> list[tuple[str, str | None]]:
    """What "CA", "Ontario" or "UK" can mean, likeliest first, as (country, region)."""
    key = _norm(text)
    found: list[tuple[str, str | None]] = []
    if key in _US_STATE_TZ:
        found.append(("US", key.upper()))
    if key in _US_STATES:
        found.append(("US", _US_STATES[key]))
    if key in _CA_PROVINCES or key.upper() in _CA_PROVINCES.values():
        found.append(("CA", _CA_PROVINCES.get(key, key.upper())))
    if key in _GB_NATIONS:
        found.append(("GB", _GB_NATIONS[key]))
    elif key in _COUNTRY_HINTS:
        found.append((_COUNTRY_HINTS[key][2], None))
    elif key in _COUNTRY_CODES:
        found.append((_COUNTRY_CODES[key], None))
    elif key.upper() in _CURRENCY_BY_COUNTRY:
        found.append((key.upper(), None))
    return found


def _split_city(raw: str) -> tuple[str, list[list[tuple[str, str | None]]]]:
    """Split "Columbus, OH", "Columbus OH USA" or "Columbus" into a name and qualifiers."""
    parts = [part.strip() for part in raw.split(",") if _norm(part)]
    if not parts:
        return "", []
    name, rest = parts[0], [_qualifiers(part) for part in parts[1:]]
    words = name.split()
    while len(words) > 1 and _place_key(" ".join(words)) not in _places():
        size = next((n for n in (3, 2, 1) if len(words) > n and _qualifiers(" ".join(words[-n:]))), None)
        if size is None:
            break
        rest.append(_qualifiers(" ".join(words[-size:])))
        words = words[:-size]
    return " ".join(words), [options for options in rest if options]


def _find_place(name: str, qualifiers: list[list[tuple[str, str | None]]]) -> tuple | None:
    def fits(place: tuple) -> bool:
        return all(any(place[1] == country and region in (None, place[2]) for country, region in options)
                   for options in qualifiers)

    matches = [place for place in _places().get(_place_key(name), []) if fits(place)]
    if len(matches) > 1 and qualifiers:
        # "Toronto, CA" could be California or Canada: prefer the likelier reading.
        for country, region in qualifiers[0]:
            preferred = [p for p in matches if p[1] == country and region in (None, p[2])]
            if preferred:
                return preferred[0]
    return matches[0] if matches else None


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 12742 * math.asin(math.sqrt(min(1.0, a)))


@lru_cache(maxsize=256)
def _resolve(raw: str) -> dict:
    name, qualifiers = _split_city(raw)
    place = _find_place(name, qualifiers)
    alias = _CITY_ALIASES.get(_norm(name))
    if alias or _norm(name) == "new york city":
        name = "New York" if "new york" in (alias or _norm(name)) else alias.title()
    curated = _CITY_DEFAULTS.get(_norm(name))
    if curated and not qualifiers:
        # A bare name keeps its well-known meaning, e.g. "Portland" is in Oregon.
        near = [p for p in _places().get(_place_key(name), [])
                if distance_km(p[3], p[4], curated["lat"], curated["lon"]) < 60]
        return {**curated, "name": name, "region": (near[0][2] or None) if near else None, "matched": True}
    if place:
        lat, lon = place[3], place[4]
        if curated and distance_km(lat, lon, curated["lat"], curated["lon"]) < 60:
            lat, lon = curated["lat"], curated["lon"]
        return {
            "timezone": place[5], "currency": _CURRENCY_BY_COUNTRY.get(place[1], "USD"), "country": place[1],
            "lat": lat, "lon": lon, "name": name, "region": place[2] or None, "matched": True,
        }
    if qualifiers:
        # A place too small for the bundled list still gets its state or country defaults.
        country, region = qualifiers[0][0]
        zone = _US_STATE_TZ.get((region or "").lower()) if country == "US" else None
        zone = zone or next((hint[0] for hint in _COUNTRY_HINTS.values() if hint[2] == country), None)
        if zone:
            return {"timezone": zone, "currency": _CURRENCY_BY_COUNTRY.get(country, "USD"), "country": country,
                    "lat": None, "lon": None, "name": name, "region": region, "matched": True}
    # Substring city check (e.g. "Greater London")
    full = _norm(raw)
    for key, info in _CITY_DEFAULTS.items():
        if re.search(rf"\b{re.escape(key)}\b", full):
            return {**info, "name": key.title(), "region": None, "matched": True}
    return {"timezone": "UTC", "currency": "USD", "country": None, "lat": None, "lon": None,
            "name": name or None, "region": None, "matched": False}


def resolve_city_meta(city: str | None) -> dict:
    """Resolve timezone, currency, country, region, and center for a city string, offline.

    ``matched`` is False when the city is unknown, so callers can ask the user
    or geocode it rather than silently assuming a place.
    """
    return dict(_resolve(city.strip() if isinstance(city, str) else ""))


def is_us_city(city: str | None, currency: str | None = None) -> bool:
    meta = resolve_city_meta(city)
    if meta["country"] == "US":
        return True
    if meta["country"] is not None:
        return False
    return (currency or "").upper() == "USD"


__all__ = ["distance_km", "is_us_city", "resolve_city_meta"]
