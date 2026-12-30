"""One command from nothing to a ranked shortlist: brief, workplaces, homes, commutes, ranking."""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from typing import Callable
from urllib import error, request
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import cli
from .adverts import ROOM_TAG
from .cities_meta import _US_STATES, resolve_city_meta
from .config import default_config, load_config, save_config
from .ranking import _fmt_money, shown_minutes
from .reach import API, USER_AGENT, commute_date, has_timetable
from .recheck import open_ads
from .search import APPROXIMATE, LISTING_FLAGS, income_restricted, listing_flags, might_fit

STAGES = (
    ("brief", "Your search"),
    ("workplaces", "Workplaces"),
    ("collect", "Collecting apartments"),
    ("locate", "Placing them on the map"),
    ("commute", "Timing commutes"),
    ("ads", "Opening Craigslist listings"),
    ("rank", "Ranking"),
)
MODE_WORDS = {
    "transit": "transit", "public transit": "transit", "public transport": "transit", "bus": "transit", "train": "transit",
    "subway": "transit", "metro": "transit", "tube": "transit", "tram": "transit", "rail": "transit",
    "bike": "bike", "bicycle": "bike", "cycle": "bike", "cycling": "bike", "biking": "bike",
    "walk": "walk", "walking": "walk", "foot": "walk", "on foot": "walk",
    "drive": "drive", "driving": "drive", "car": "drive",
}
KM_AROUND_CITY = 50  # Past this, a workplace is only believed if its town was typed too.
MAX_KM_FROM_CITY = 120
GEOCODE_CAP = 60
_CURRENCIES = {"US": "USD", "CA": "CAD", "GB": "GBP", "AU": "AUD", "NZ": "NZD", "JP": "JPY", "CH": "CHF", "MX": "MXN",
               "SE": "SEK", "NO": "NOK", "DK": "DKK", "PL": "PLN", "CZ": "CZK", "IN": "INR", "BR": "BRL", "SG": "SGD",
               "HK": "HKD", "KR": "KRW", "ZA": "ZAR", "IL": "ILS", "HU": "HUF"}
_EURO = {"AT", "BE", "HR", "CY", "EE", "FI", "FR", "DE", "GR", "IE", "IT", "LV", "LT", "LU", "MT", "NL", "PT", "SK", "SI", "ES", "BG"}

Progress = Callable[[str, str, str], None]


class NeedsAnswer(ValueError):
    """The search stopped before any rental site was read, because a commute could not be timed as asked."""


def _quiet(stage: str, status: str, message: str) -> None:
    pass


def money(value) -> float:
    """Accept 1100, "1,100" or "$1,100"."""
    if isinstance(value, bool):
        raise ValueError("Enter a number such as 1100")
    if isinstance(value, (int, float)):
        return float(value)
    text = re.sub(r"[^\d.]", "", str(value))
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", text):  # 1.100 is how much of Europe writes 1,100.
        text = text.replace(".", "")
    try:
        return float(text)
    except ValueError:
        raise ValueError(f"{value!r} is not a number I can read; write it like 1100") from None


def _modes(text: str) -> list[str] | None:
    words = [w.strip() for w in re.split(r"\s*(?:/|\+|&|\bor\b|\band\b)\s*", text.strip().lower())]
    if not words or any(w not in MODE_WORDS for w in words):
        return None
    modes = list(dict.fromkeys(MODE_WORDS[w] for w in words))
    # A bus trip that is quicker on foot should count as the walk.
    return modes + ["walk"] if "transit" in modes and "walk" not in modes else modes


_AT_HOME = re.compile(r"(?:(?:works?|working|studies|studying)\s+)?(?:(?:from|at)\s+)?home|remote(?:ly)?|wfh|no (?:commute|workplace)", re.I)


def parse_work(text: str) -> dict:
    """Read "Alex: 500 W 2nd St, 35 min, transit" into a name, place, limit and modes.

    "Jo: works from home" names someone who shares the rent and has no commute, so their place is None.
    """
    raw = " ".join(str(text or "").split())
    named = re.match(r"^([^:,]{1,40}):\s*(.+)$", raw)
    name, rest = (named.group(1).strip(), named.group(2)) if named else (None, raw)
    if name and _AT_HOME.fullmatch(rest.strip(" .")):
        return {"name": name, "place": None, "minutes": None, "modes": None, "days": None}
    parts = [p.strip() for p in rest.split(",") if p.strip()]
    minutes = modes = days = None
    while len(parts) > 1:
        token = parts[-1].lower()
        timed = re.fullmatch(r"(?:under |max |up to |within )?(\d{1,3})\s*(m|min|mins|minutes?)?\.?(?:\s+(?:by\s+|on\s+)?(.+))?", token)
        tail = _modes(timed.group(3)) if timed and timed.group(3) else None
        lone_coordinate = len(parts) == 2 and re.fullmatch(r"-?\d+(\.\d+)?", parts[0])
        weekly = re.fullmatch(r"([1-7])\s*(?:days?|x)(?:\s*(?:/|a|per)\s*week)?", token)
        if weekly and days is None:
            days = int(weekly.group(1))
        elif _modes(re.sub(r"^by ", "", token)) and modes is None:
            modes = _modes(re.sub(r"^by ", "", token))
        elif timed and minutes is None and not lone_coordinate and (tail or not timed.group(3)):
            minutes = int(timed.group(1))
            modes = modes or tail
        else:
            break
        parts.pop()
    place = ", ".join(parts)
    if not place or re.fullmatch(r"\d{1,3}\s*(m|min|mins|minutes?)", place.lower()) or _modes(place):
        raise ValueError('Write a workplace like "Alex: 500 W 2nd St, 35 min, transit"')
    if minutes is not None and minutes < 1:
        raise ValueError("The commute limit must be at least 1 minute")
    return {"name": name, "place": place, "minutes": minutes, "modes": modes, "days": days}


def _coordinates(place: str) -> tuple[float, float] | None:
    match = re.fullmatch(r"(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)", place.strip())
    if not match:
        return None
    lat, lon = float(match.group(1)), float(match.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError(f"{place} is not a latitude,longitude pair")
    return lat, lon


def _transitous(path: str, **params) -> list:
    url = f"{API}{path}?{urlencode(params, safe=',')}"
    try:
        with request.urlopen(request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}), timeout=20) as response:
            answer = json.loads(response.read(4 * 1024 * 1024))
    except (error.URLError, TimeoutError, OSError, ValueError):
        return []
    return [item for item in answer if isinstance(item, dict)] if isinstance(answer, list) else []


def _public_routing(config: dict) -> bool:
    routing = config.get("routing") or {}
    return routing.get("engine", "transitous") == "transitous" and not routing.get("network_dir")


_PLAIN_WORDS = {"the", "of", "at", "and", "in", "on", "st", "street", "ave", "avenue", "rd", "road", "north", "south", "east", "west"}


def match_label(place: str, match: str, city: str) -> str:
    """What to show for a place that was found. A map service may name only the area around it, such as "Allandale" for
    a campus, so a match that shares no word with what was typed is shown beside it and not in its place."""
    words = lambda text: set(re.findall(r"[^\W_]+", text.casefold())) - _PLAIN_WORDS  # noqa: E731
    if words(place) & words(match) - words(city):
        name, *rest = (part.strip() for part in match.split(","))
        if re.match(r"\d", place) or re.match(r"\d", name) or not words(place) & words(name) - words(city):
            return match
        # A name needs only its street after it. The rest is house numbers without one, areas and counties.
        street = next((at for at, part in enumerate(rest[:2]) if cli.names_a_street(re.sub(r"\d+", "", part))), None)
        return ", ".join([name, " ".join(rest[: street + 1])] if street is not None else [name])
    return f"{place} (the map calls this spot {match.split(',')[0].strip()})"


def _names_its_town(place: str, address: str) -> bool:
    """Whether what was typed names the town of a match, as "Adobe, San Jose" does for a street in San Jose."""
    words = lambda text: set(re.findall(r"[^\W_]+", text.casefold()))  # noqa: E731
    states = {*_US_STATES, *(code.lower() for code in _US_STATES.values()), "united states"}
    towns = [part.strip().casefold() for part in address.split(",")[1:]]
    return any(words(town) <= words(place) for town in towns if town not in states and re.search(r"[^\W\d_]", town))


_SHORT = {"street": "st", "saint": "st", "avenue": "ave", "road": "rd", "drive": "dr", "boulevard": "blvd", "place": "pl", "court": "ct", "lane": "ln",
          "parkway": "pkwy", "highway": "hwy", "square": "sq", "terrace": "ter", "plaza": "plz", "center": "ctr", "centre": "ctr", "mount": "mt", "fort": "ft",
          "north": "n", "south": "s", "east": "e", "west": "w", "northeast": "ne", "northwest": "nw", "southeast": "se", "southwest": "sw",
          "first": "1st", "second": "2nd", "third": "3rd", "fourth": "4th", "fifth": "5th", "sixth": "6th", "seventh": "7th", "eighth": "8th",
          "ninth": "9th", "tenth": "10th", "theatre": "theater"}
SAME_SPOT_KM = 1  # A building, its entrance and its bus stop share a name. Two of a chain are farther apart than this.


def _spelled(text: str) -> list[str]:
    """The words that tell places apart, spelled one way, so "500 West 2nd Street" and "500 W 2ND ST" agree."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    words = re.findall(r"[^\W_]+", re.sub(r"['’.]", "", plain))
    return [_SHORT.get(word, word) for word in words if word not in ("the", "of", "at", "and")]


def is_the_place(place: str, address: str, city: str) -> bool:
    """Whether a match is what was typed, and not only something near it with a similar name.

    A name has to be the whole name: "Statehouse Varsity" is not "Ohio Statehouse". An address has to hold every word
    that was typed, with the house number. Whatever follows a comma, such as a street or a town, has to be there too."""
    region = {*_spelled(city), *(word for state in _US_STATES for word in _spelled(state) if len(word) > 1), *(code.lower() for code in _US_STATES.values()), "usa", "us"}
    name, *rest = re.sub(r"(?i)(?:\b(?:suite|ste|unit|apt|floor|fl|room)\b\.?|#)\s*\w+|\b\d+(?:st|nd|rd|th) floor\b", "", place).split(",")
    typed, held, title = _spelled(name), set(_spelled(address)), _spelled(address.split(",")[0])
    if not typed or any(word not in held and word not in region and not re.fullmatch(r"\d{5}", word) for part in rest for word in _spelled(part)):
        return False
    if sorted(typed) == sorted(title):
        return True
    trimmed = list(typed)
    while len(trimmed) > 1 and (trimmed[-1] in region or len(trimmed) > 2 and re.fullmatch(r"\d{5}", trimmed[-1])):
        trimmed.pop()  # "Willis Tower Chicago" is Willis Tower, though "University of Chicago" is not just any university.
    if len(trimmed) > 1 and sorted(trimmed) == sorted(title):
        return True
    crossing = re.search(r"&|\band\b", place) and re.search(r"&|\band\b", address, re.I)
    return bool(crossing or re.match(r"\s*\d", name) or re.search(r"\d\w?\s*$", name)) and set(trimmed) <= held


def _short_address(address: str) -> str:
    """A map service's address without the county, postcode and country, with the house number beside its street."""
    parts = [part.strip() for part in address.replace(":", " ").split(",")]
    parts = [part for part in parts if part and not re.fullmatch(r"(?i).* county|united states(?: of america)?|usa|[\d-]{5,}", part)]
    joined = []
    for part in parts:
        if joined and re.fullmatch(r"\d+\w?", joined[-1]):
            joined[-1] += f" {part}"
        else:
            joined.append(part)
    return ", ".join(joined)


class UnsurePlace(ValueError):
    """Nothing has the exact name that was typed. ``maybe`` holds the nearest things to it, for the person to choose from."""

    def __init__(self, message: str, maybe: list[dict]):
        super().__init__(message)
        self.maybe = maybe


def _chosen(place: str, config: dict) -> dict | None:
    """A place the person picked from a list, or one already found for this city, so searching again never moves a workplace and times every trip afresh."""
    offered = [spot for person in config.get("not_placed") or [] for spot in person.get("maybe") or []]
    center = config.get("center")
    kept = [{"matched": d.get("matched_address") or d.get("name"), "name": d.get("name"), "lat": d["lat"], "lon": d["lon"]} for p in config.get("people") or []
            for d in p.get("destinations") or [] if d.get("lat") is not None and d.get("lon") is not None]
    kept = [spot for spot in kept if spot["matched"] == spot["name"] or center and cli._km_apart(center, (spot["lat"], spot["lon"])) <= MAX_KM_FROM_CITY]
    spot = next((spot for spot in offered + kept if place.casefold() in (str(spot["matched"]).casefold(), str(spot.get("name")).casefold())), None)
    return spot and {"lat": spot["lat"], "lon": spot["lon"], "matched": spot["matched"], "provider": "your choice"}


def locate(place: str, store, config: dict) -> dict:
    """Match a workplace near the search city. Raises ValueError with advice when nothing has the name that was typed."""
    from .geocode import geocode_any
    pair = _coordinates(place)
    if pair:
        return {"lat": pair[0], "lon": pair[1], "matched": f"{pair[0]:g}, {pair[1]:g}", "provider": "your coordinates"}
    if chosen := _chosen(place, config):
        return chosen
    city, center = config.get("city", ""), config.get("center")
    names_city = city.split(",")[0].strip().lower() in place.lower()
    queries = [place] if not city else [place, f"{place}, {city}"] if names_city else [f"{place}, {city}", place]
    near_city = f"near {city}" if city else "on the map"
    if re.match(r"^\d", place) and "," in place and names_city:
        queries = queries[:1]
    # The US Census knows streets and not buildings: asked for "Ohio Statehouse" it answers with a Statehouse Court two hours away.
    street = re.match(r"\d", place) or re.search(r"&|\band\b", place)
    failure = None

    def planner():  # Better at campus, company and building names than the address services.
        for item in _transitous("geocode", text=place, place=f"{center[0]},{center[1]}", placeBias=3):
            try:
                spot = {"lat": float(item["lat"]), "lon": float(item["lon"])}
            except (KeyError, TypeError, ValueError):
                continue
            areas = [a.get("name") for a in item.get("areas") or [] if isinstance(a, dict) and a.get("default")]
            road = " ".join(str(item[key]) for key in ("houseNumber", "street") if item.get(key)) if item.get("street") != item.get("name") else ""
            yield {**spot, "address": ", ".join(str(x) for x in [item.get("name"), road, *areas] if x)}

    def answers():
        nonlocal failure
        for query in queries:
            try:
                found = geocode_any(query, store.workspace / "geocodes", city=city, currency=config.get("currency", "USD"), provider="auto" if street else "nominatim")
            except (RuntimeError, OSError) as exc:
                failure = exc
                continue
            yield found.get("provider", ""), found.get("matches", [])
        if center and _public_routing(config):
            yield "Transitous / OpenStreetMap", list(planner())

    near, far, several = [], None, False
    for provider, matches in answers():
        exact = []
        for match in matches:
            km = cli._km_apart(center, (match["lat"], match["lon"])) if center else 0
            if km <= KM_AROUND_CITY or km <= MAX_KM_FROM_CITY and _names_its_town(place, match["address"]):
                near.append(match)
                if is_the_place(place, match["address"], city):
                    exact.append(match)
            else:
                far = far or (match["address"], km)
        if exact:
            first = exact[0]
            if all(cli._km_apart((first["lat"], first["lon"]), (other["lat"], other["lon"])) <= SAME_SPOT_KM for other in exact):
                return {"lat": first["lat"], "lon": first["lon"], "matched": match_label(place, first["address"], city), "provider": provider}
            near, several = exact, True
            break
    advice = "Use a full street address or lat,lon (right-click the spot in any online map to copy it)."
    if near:
        maybe = {}
        for match in near:
            label = _short_address(match["address"])
            if label in maybe and cli._km_apart((maybe[label]["lat"], maybe[label]["lon"]), (match["lat"], match["lon"])) > SAME_SPOT_KM:
                label = f"{label} ({match['lat']:.4f} {match['lon']:.4f})"
            maybe.setdefault(label, {"matched": label, "lat": match["lat"], "lon": match["lon"]})
        maybe = list(maybe.values())[:3]
        said = "is more than one place" if several else "has no exact match"
        raise UnsurePlace(f'"{place}" {said} {near_city}. Did you mean {" or ".join(chr(34) + spot["matched"] + chr(34) for spot in maybe)}? '
                          f"If so, give it exactly as written here. If not: {advice[0].lower()}{advice[1:]}", maybe)
    if far:
        address, km = far
        away = f"{km / 1.609:,.0f} miles" if config.get("currency", "USD") in ("USD", "GBP") else f"{km:,.0f} km"
        town = " If that is the place, add its town." if km <= MAX_KM_FROM_CITY else ""
        raise ValueError(f'"{place}" only matched somewhere far from {city}: {address}, about {away} away.{town} {advice}')
    if failure:
        raise ValueError(f'"{place}" could not be looked up ({failure}). {advice}')
    raise ValueError(f'"{place}" was not found {near_city}. {advice}')


def look_up(place: str, store, config: dict) -> dict:
    """``locate`` for the app and the command line: the one match, or the closest places to choose from in ``maybe``."""
    if not isinstance(place, str) or not 0 < len(place.strip()) <= 500:
        raise ValueError("Give one place, in 500 characters or fewer")
    if config.get("city") and not config.get("center"):  # Without it, a match in another town can't be told from one nearby.
        config = {**config, "center": _city_facts(config["city"], store, config)[0]["center"]}
    try:
        spot = locate(place.strip(), store, config)
    except UnsurePlace as exc:
        return {"matches": [], "maybe": exc.maybe, "message": str(exc)}
    return {"matches": [{"address": spot["matched"], "lat": spot["lat"], "lon": spot["lon"]}], "maybe": [], "provider": spot["provider"]}


def _city_facts(city: str, store, config: dict) -> tuple[dict, str | None]:
    """Work out centre, timezone and currency, asking OpenStreetMap only when the built-in table lacks them."""
    from .geocode import geocode_nominatim
    meta = resolve_city_meta(city)
    facts = {"timezone": meta["timezone"], "currency": meta["currency"], "center": None}
    if meta.get("lat") is not None:
        facts["center"] = [meta["lat"], meta["lon"]]
        return facts, None
    try:
        matches = geocode_nominatim(city, store.workspace / "geocodes")["matches"]
    except (RuntimeError, OSError):
        matches = []
    if not matches:
        if meta["matched"]:
            return facts, None
        return facts, f"{city} was not recognised, so times use {facts['timezone']} and rents use {facts['currency']}. Add --timezone and --currency to correct that."
    facts["center"] = [matches[0]["lat"], matches[0]["lon"]]
    country = None
    if _public_routing(config):
        for item in _transitous("reverse-geocode", place=f"{facts['center'][0]},{facts['center'][1]}"):
            if item.get("tz"):
                try:
                    ZoneInfo(item["tz"])
                    facts["timezone"], country = item["tz"], item.get("country")
                    break
                except (KeyError, ValueError, OSError):
                    pass
    if country:
        facts["currency"] = _CURRENCIES.get(country) or ("EUR" if country in _EURO else facts["currency"])
        return facts, None
    if meta["matched"]:
        return facts, None
    named = resolve_city_meta(matches[0]["address"])
    facts.update(timezone=named["timezone"], currency=named["currency"])
    return facts, f"Timezone set to {facts['timezone']} and currency to {facts['currency']} from {matches[0]['address']}. Add --timezone or --currency to correct that."


def _number(value, label: str) -> float | None:
    if value in (None, ""):
        return None
    try:
        return money(value)
    except ValueError:
        raise ValueError(f"{label} must be a number") from None


def _same_city(a: str, b: str) -> bool:
    return a.split(",")[0].strip().lower() == b.split(",")[0].strip().lower()


def saved_search(store) -> dict | None:
    """The workspace's configuration if it already holds a search."""
    if not (store.workspace / "config.json").exists():
        return None
    config = load_config(store.workspace)
    return config if config.get("city") else None


def save_brief(store, ask: dict) -> tuple[dict, list[str]]:
    """Merge what was asked for into the saved search. Anything left out keeps its saved value."""
    if not (store.workspace / "config.json").exists():
        save_config(store.workspace, default_config())
    config = load_config(store.workspace)
    notes = []
    saved_city = config.get("city", "")
    city = " ".join(str(ask.get("city") or saved_city).split())
    if not city:
        raise ValueError('Name a city, for example: goldblum find "Austin, TX"')
    if saved_city and not _same_city(city, saved_city) and (store.listings() or config.get("people")):
        slug = re.sub(r"[^a-z0-9]+", "-", city.split(",")[0].lower()).strip("-") or "new-search"
        raise ValueError(f'This folder already holds a search for {saved_city}. Keep them apart with: goldblum --workspace {slug} find "{city}"')
    new_city = not saved_city or not _same_city(city, saved_city)
    if saved_city and not new_city:
        city = saved_city
    search = dict(config.get("search") or {})
    for key, name, label in (("min_bedrooms", "beds", "Bedrooms"), ("min_bathrooms", "baths", "Bathrooms"),
                             ("min_sqft", "sqft", "Square feet")):
        if ask.get(name) not in (None, ""):
            search[key] = _number(ask[name], label)
    if ask.get("move_in"):
        search["move_in_date"] = str(ask["move_in"])
    elif ask.get("move_in") == "":  # The form was sent with the date cleared.
        search.pop("move_in_date", None)
    for key, name in (("pets_required", "pets"), ("parking_required", "parking")):
        if ask.get(name) is not None:
            search[key] = bool(ask[name])
    if ask.get("income_restricted"):
        search["income_restricted"] = str(ask["income_restricted"])
    workers = ask.get("work") or []
    named = {str(p.get("name") or p["id"]).lower() for p in config.get("people", [])} | {n.lower() for n in config.get("at_home") or []} | {(w["name"] or "").lower() for w in workers}
    had = search.get("residents")
    if ask.get("people") not in (None, ""):
        search["residents"] = int(_number(ask["people"], "People"))
    else:
        search["residents"], note = _split_between(search, had, len(named))
        notes += note
    budget, total = _number(ask.get("budget"), "Budget"), _number(ask.get("max_rent"), "Maximum rent")
    if budget is not None:
        search["budget_per_person"], search["max_rent"] = budget, total
    elif total is not None:
        search["max_rent"], search["budget_per_person"] = total, None
    elif search.get("budget_per_person") and search["residents"] != had:
        search["max_rent"] = None  # Recomputed from the per-person budget.
    facts = {"timezone": None, "currency": None}
    if new_city or not config.get("center"):
        facts, warning = _city_facts(city, store, config)
        if facts["center"]:
            config["center"] = facts["center"]
        else:
            config.pop("center", None)
        if warning and not ask.get("timezone"):
            notes.append(warning)
        save_config(store.workspace, config)
    keep = not new_city
    cli.setup(store, city, search, timezone=ask.get("timezone") or (config["timezone"] if keep else facts["timezone"]),
              currency=ask.get("currency") or (config["currency"] if keep else facts["currency"]))
    return load_config(store.workspace), notes


def _split_between(search: dict, had, people: int) -> tuple[int, list[str]]:
    """How many people share the rent when nobody said: everyone with a workplace, or at first one per bedroom."""
    count = min(20, max(int(had or 0), people, int(search.get("min_bedrooms") or 1) if not had else 1))
    if not had and count > max(1, people):
        return count, [f"Splitting the rent {count} ways, one person per bedroom. Use --people to change that."]
    return count, []


def describe_brief(config: dict) -> str:
    search, currency = config.get("search") or {}, config.get("currency", "USD")
    bits = []
    if search.get("min_bedrooms"):
        bits.append(f"{search['min_bedrooms']:g}+ bed")
    if search.get("min_bathrooms"):
        bits.append(f"{search['min_bathrooms']:g}+ bath")
    if search.get("min_sqft"):
        bits.append(f"{search['min_sqft']:g}+ sq ft")
    people = search.get("residents") or 1
    if search.get("max_rent"):
        each = f"{_fmt_money(search['max_rent'] / people, currency)} each for {people} ({_fmt_money(search['max_rent'], currency)} total)"
        bits.append("up to " + (each if people > 1 else _fmt_money(search["max_rent"], currency)))
    return f"{config['city']}: " + (", ".join(bits) or "no limits set")


def _add_worker(config: dict, work: dict, spot: dict) -> dict:
    people = config.setdefault("people", [])
    name = work["name"] or f"Person {len(people) + 1}"
    person = next((p for p in people if str(p.get("name") or p["id"]).lower() == name.lower()), None)
    if person is None:
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "person"
        taken, ident, n = {p["id"] for p in people}, base, 2
        while ident in taken:
            ident, n = f"{base}-{n}", n + 1
        person = {"id": ident, "name": name, "modes": ["walk", "transit"], "max_minutes": None, "destinations": []}
        people.append(person)
    if work["modes"]:
        person["modes"] = work["modes"]
    if work["minutes"] is not None:
        person["max_minutes"] = work["minutes"]
    old = person["destinations"][0] if person["destinations"] else {}
    person["destinations"] = [{
        **old, "id": old.get("id") or "work", "name": work["place"][:200], "lat": spot["lat"], "lon": spot["lon"],
        "days_per_week": work["days"] or old.get("days_per_week") or 5, "matched_address": spot["matched"],
    }] + person["destinations"][1:]
    return person


def limits_text(person: dict) -> str:
    modes = [m for m in person["modes"] if m != "walk" or person["modes"] == ["walk"]]
    cap = person.get("max_minutes")
    return (f"up to {cap:g} min" if cap else "no time limit") + " by " + " or ".join(modes)


def home_rows(value: dict) -> list[dict]:
    """Ranked homes in the shape printed by find, sent by watch and returned by --json. No workplace details."""
    config = value["config"]
    listings = {str(row["id"]): row for row in value["listings"]}
    commutes = {str(r["listing_id"]): r for r in value["rankings"]}
    names = {p["id"]: str(p.get("name") or p["id"]) for p in config.get("people", [])}
    rows = []
    for scored in value["scored"]:
        listing = listings.get(str(scored["listing_id"]))
        if listing is None:
            continue
        timed = commutes.get(str(scored["listing_id"])) or {}
        over, unknown = list(scored.get("excluded") or []), list(scored.get("needs_check") or [])
        rows.append({
            "id": listing["id"], "rank": scored.get("rank"), "score": scored.get("score"), "passes": bool(scored.get("passes")),
            "untimed": bool(scored.get("eligible")) and "commute" in unknown, "to_check": might_fit(scored),
            "approximate": bool(scored.get("approximate")), "approximate_reason": APPROXIMATE.get(scored.get("approximate")),
            "title": listing.get("title"), "address": listing.get("address"), "url": listing.get("url"), "source": listing.get("source"),
            "currency": config.get("currency", "USD"), "rent_each": scored.get("cost_per_person"),
            "rent_total": scored.get("effective_monthly_cost"),
            "bedrooms": listing.get("bedrooms"), "bathrooms": listing.get("bathrooms"),
            "commutes": [
                {"name": names.get(p["person_id"], p["person_id"]), "minutes": shown_minutes(p["worst_leg_minutes"], p.get("max_minutes")) if p.get("worst_leg_minutes") is not None else None,
                 "mode": p.get("best_mode"), "cap": p.get("max_minutes"), "over": bool(p.get("over_cap")),
                 "status": p.get("status"), "rough": bool(p.get("rough"))}
                for p in timed.get("people", [])
            ] or [{"name": name, "minutes": None, "mode": None, "cap": None, "over": False, "status": "unknown"} for name in names.values()],
            "over_limits": over, "unknown": unknown, "flags": listing_flags(listing), "income_restricted": income_restricted(listing),
            "reasons": list(scored.get("reasons") or []), "warnings": list(scored.get("warnings") or []),
            "also_on": [{"id": c.get("listing_id"), "source": c.get("source"), "url": c.get("url")} for c in scored.get("also_on") or []],
            "copy_of": scored["group_lead"] if scored.get("group_lead") not in (None, scored["listing_id"]) else None,
            "ruled_out": cli.off_the_list(listing),
        })
    return rows


def tally(rows: list[dict]) -> dict:
    """The counts that find, watch and the app all report. One home on two sites counts once."""
    homes = [r for r in rows if not r["copy_of"]]
    return {"homes": len(homes), "passing": sum(r["passes"] and not r["ruled_out"] for r in homes),
            "to_check": sum(r["to_check"] and not r["ruled_out"] for r in homes),
            "untimed": sum(r["untimed"] and not r["ruled_out"] for r in homes)}


def not_timed_yet(count: int) -> str:
    return f"{count:,} more {'has' if count == 1 else 'have'} no commute time yet"


def might_fit_too(count: int) -> str:
    return f"{count:,} more might, but the listing leaves something out"


def repost_key(home: dict) -> str | None:
    """The same home advertised twice, or again under a new listing number."""
    where = str(home["address"] or "")
    if not cli.names_a_street(where):  # Only a neighbourhood; the title has to match as well.
        where += str(home["title"] or home["id"])
    return f"{re.sub(r'[^a-z0-9]+', '', where.lower())}|{home['rent_total']:g}|{home['bedrooms']}" if home["rent_total"] is not None else None


def _plural(count: int, word: str, many: str | None = None) -> str:
    return f"{count:,} {word if count == 1 else many or word + 's'}"


def gather(store, progress: Progress = _quiet, geocode_limit: int = GEOCODE_CAP, reading=None) -> dict:
    """Collect, locate and time homes for the saved search. Every stage may fail without losing the others.

    ``reading`` is the Goldblum page reading more sites in the person's own Chrome meanwhile; it is waited for before anything is timed.
    """
    outcome = {"problems": [], "sources_ok": set()}
    config = load_config(store.workspace)
    routing = config.setdefault("routing", {"engine": "transitous"})
    # A fixed day keeps saved commutes valid from one run to the next; it moves on once it has passed.
    if routing.get("engine", "transitous") != "r5r" and not routing.get("network_dir") and routing.get("date") != commute_date(config):
        routing["date"] = commute_date(config)
        save_config(store.workspace, config)

    def problem(stage, text):
        outcome["problems"].append(text)
        progress(stage, "warning", text)

    enabled = [s for s in config.get("sources", []) if s.get("enabled")]
    progress("collect", "running", f"Checking {_plural(len(enabled), 'source')} ..." if enabled else "No sources to check")
    try:
        def heard(source, summary):
            name = source.get("name") or source["id"]
            if summary["status"] in ("error", "blocked", "unimplemented"):
                problem("collect", f"{name}: {str(summary.get('message') or summary['status'])[:300]}")
            else:
                outcome["sources_ok"].add(source["id"])
                progress("collect", "running", f"{name}: {_plural(summary['homes'], 'apartment')}")

        cli.collect(store, progress=heard)
        if not enabled and config.get("sources") and not reading:
            problem("collect", "Every source is turned off. Turn some on under Brief & sources.")
        elif not enabled and not reading:
            problem("collect", f"There is no ready-made source for {config['city']} yet. Add a local property manager or a listings page in the app under Brief & sources.")
        if reading:
            progress("collect", "running", "Waiting for the sites open in your Chrome ...")
            if not reading.wait():
                problem("collect", "The Goldblum page was closed before it had read every site in your Chrome. Search again to read the rest.")
        progress("collect", "done", f"{_plural(len(store.listings()), 'apartment')} saved in total")
    except (ValueError, OSError, RuntimeError) as exc:
        problem("collect", f"Collecting stopped: {exc}")

    listings = store.listings()
    unplaced = [r for r in listings if r.get("lat") is None]
    missing = [r for r in unplaced if cli.names_a_street(r.get("address"))]
    if missing:
        progress("locate", "running", f"Looking up addresses for {_plural(len(missing), 'apartment')}, about one a second ...")
        try:
            result = cli.geocode_listings(store, geocode_limit)
            text = f"{result['listings_updated']} of {_plural(len(missing), 'apartment')} placed"
            if result["over_limit"]:
                text += f"; {result['over_limit']} left for next time ({geocode_limit} lookups per run)"
            progress("locate", "done", text)
        except (ValueError, OSError, RuntimeError) as exc:
            problem("locate", f"Address lookup stopped: {exc}")
    else:
        progress("locate", "done", "Every apartment with a street address already has a location" if listings else "Nothing to place")
    if len(unplaced) > len(missing):
        progress("locate", "note", f"{_plural(len(unplaced) - len(missing), 'listing')} without a street address, so no commute for those")

    located = sum(r.get("lat") is not None for r in store.listings())
    people = config.get("people", [])
    if not people:
        progress("commute", "skipped", 'No workplaces yet. Add one with --work "Alex: 500 W 2nd St, 35 min, transit"')
    elif not located:
        progress("commute", "skipped", "No apartments with a location to time")
    else:
        progress("commute", "running", f"Timing trips there and back for {_plural(len(people), 'person', 'people')} ...")
        try:
            told = [0]

            def moved(part):
                tenth = int(part * 10)
                if tenth > told[0]:
                    told[0] = tenth
                    progress("commute", "running", f"{tenth * 10}% timed")

            payload = cli.route(store, only_new=True, progress=moved)
            if not any(r.get("outbound_minutes") is not None for r in payload["results"]):
                problem("commute", "The router returned no trips. Apartments are ranked without commutes. Search again to retry.")
            else:
                from .routing import rank_listings
                ranked = rank_listings([r for r in store.listings() if r.get("lat") is not None], people, payload)
                timed = sum(r["complete"] for r in ranked)
                for warning in payload.get("warnings") or []:
                    problem("commute", str(warning))
                progress("commute", "done", f"{timed} of {_plural(located, 'apartment')} timed for everyone")
        except Exception as exc:  # The shortlist is still useful without commutes.
            problem("commute", f"Commutes could not be timed: {exc}. Apartments are ranked without them. Search again to retry.")
    read_ads(store, progress, problem)
    return outcome


def read_ads(store, progress: Progress, problem) -> None:
    """Open the Craigslist ads that fit or might, since its search results leave out photos and street addresses."""
    config = load_config(store.workspace)
    sites = {s["id"] for s in config.get("sources", []) if s.get("enabled") and s.get("adapter") == "craigslist"}
    unread = {row["id"] for row in store.listings() if not row.get("ad_opened") and row.get("source") in sites and row.get("url")}
    if not unread:
        progress("ads", "skipped", "No new Craigslist listings to read")
        return
    rows = [r for r in home_rows(cli.state(store)) if r["id"] in unread and (r["passes"] or r["to_check"]) and not r["copy_of"] and not r["ruled_out"]]
    if not rows:
        progress("ads", "skipped", "No new Craigslist listings that fit")
        return
    try:
        result = open_ads(store, rows, lambda done, total: progress("ads", "running", f"{done} of {total} read, a few seconds apart ..."))
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        problem("ads", f"Craigslist listings could not be read: {exc}")
        return
    done = f"{result['opened']} of {_plural(len(rows), 'listing')} read for their photo and address"
    if result["gone"]:
        done += f"; {result['gone']} no longer up"
    if result["refused"] or result["failed"]:
        why = f"Craigslist refused ({result['refused']}), so Goldblum stopped" if result["refused"] else f"{_plural(result['failed'], 'listing')} did not open"
        problem("ads", f"{why}. The ones not read show no photo or address.")
    progress("ads", "done", done)


def run_find(store, ask: dict | None = None, progress: Progress = _quiet, *, prepare: bool = False, reading=None) -> dict:
    """Run the whole pipeline. ``ask`` may hold city, beds, baths, sqft, budget, max_rent, people, move_in,
    pets, parking, timezone, currency and work (a list of text like "Alex: 500 W 2nd St, 35 min, transit").
    ``prepare`` stops once the search is saved, before any rental site is read, so the app opens on its filled-in form."""
    ask = dict(ask or {})
    work = ask.get("work") or []
    if isinstance(work, str):
        work = [work]
    if not isinstance(work, list) or len(work) > 20:
        raise ValueError("work must be a list of at most 20 workplaces")
    ask["work"] = [parse_work(w) for w in work]
    problems = []
    progress("brief", "running", "Saving your search ...")
    had = ((saved_search(store) or {}).get("search") or {}).get("residents")
    config, notes = save_brief(store, ask)
    progress("brief", "done", describe_brief(config))
    for note in notes:
        progress("brief", "note", note)

    # People with no commute keep their names, so the form shows everyone who was mentioned.
    placed = {(w["name"] or "").lower() for w in ask["work"] if w["place"]}
    staying = [w["name"] for w in ask["work"] if not w["place"]]
    at_home = {name.lower(): name for name in [*(config.get("at_home") or []), *staying] if name.lower() not in placed}
    config["at_home"] = list(at_home.values())
    config["people"] = [p for p in config.get("people", []) if str(p.get("name") or p["id"]).lower() not in {name.lower() for name in staying}]
    ask["work"] = [w for w in ask["work"] if w["place"]]

    matched = []
    for item in ask["work"]:
        progress("workplaces", "running", f"Finding {item['place']} ...")
        try:
            spot = locate(item["place"], store, config)
        except ValueError as exc:
            who = item["name"] or "Someone"
            problems.append(f"{who}'s commute was not saved, and they are not counted in the rent: {exc}" if ask.get("people") in (None, "")
                            else f"{who}'s commute was not saved: {exc}")
            progress("workplaces", "warning", problems[-1])
            matched.append({"name": item["name"], "place": item["place"], "matched": None, "error": str(exc),
                            **({"maybe": exc.maybe} if isinstance(exc, UnsurePlace) else {})})
            continue
        person = _add_worker(config, item, spot)
        matched.append({"name": person["name"], "place": item["place"], "matched": spot["matched"], "lat": spot["lat"], "lon": spot["lon"],
                        "provider": spot["provider"], "cap": person.get("max_minutes"), "modes": person["modes"]})
        progress("workplaces", "running", f"{person['name']}: {spot['matched']} ({limits_text(person)})")
    if ask.get("people") in (None, "") and any(m["matched"] is None for m in matched):
        # The brief counted everyone who was named. Only people whose workplace was found share the rent.
        search = config["search"]
        search["residents"], note = _split_between(search, had, len(config["people"]) + len(at_home))
        if ask.get("max_rent") in (None, "") and search.get("budget_per_person"):
            search["max_rent"] = search["budget_per_person"] * search["residents"]
        progress("workplaces", "note", describe_brief(config))
        for text in note:
            if text not in notes:
                notes.append(text)
                progress("brief", "note", text)
    routing = config.setdefault("routing", {"engine": "transitous"})
    if any("drive" in p["modes"] for p in config["people"]):
        routing["drive_enabled"] = True
    unanswered = [found["error"] for found in matched if found["matched"] is None]
    riders = [p for p in config["people"] if "transit" in p["modes"]] if ask["work"] and _public_routing(config) else []
    no_timetable = False
    if riders:
        progress("workplaces", "running", "Checking for bus and train times ...")
        spots = [(p["destinations"][0]["lat"], p["destinations"][0]["lon"]) for p in riders[:1]]
        no_timetable = has_timetable(config, spots + [tuple(config["center"])] if config.get("center") else spots) is False
    if no_timetable:
        stuck = [str(p.get("name") or p["id"]) for p in riders if not {"bike", "drive"} & set(p["modes"])]
        text = f"There are no bus or train times for {config['city']} in the free trip planner Goldblum uses"
        if stuck:
            text += f", so it can't time the trip for {' and '.join(stuck)}. Choose bike, walk or drive instead, or leave the workplace out to search without a commute."
            unanswered.append(text)
        else:
            text += ", so those trips are timed without them."
        problems.append(text)
        progress("workplaces", "warning", text)
    for key in ("filled_by_agent", "not_placed", "no_timetable"):
        config.pop(key, None)
    if no_timetable:
        config["no_timetable"] = True
    if prepare:
        config["filled_by_agent"] = True
    if prepare or unanswered:
        # The form shows these people too, with what was typed, so a place that could not be found is put right there.
        config["not_placed"] = [{**{key: item.get(key) for key in ("name", "place", "minutes", "modes")}, "why": found["error"], **({"maybe": found["maybe"]} if found.get("maybe") else {})} for item, found in zip(ask["work"], matched)
                                if found["matched"] is None]
    save_config(store.workspace, config)
    if unanswered and not prepare:
        # Minutes of reading rental sites would end in a list that ignores someone's commute, so ask while it costs nothing.
        raise NeedsAnswer(" ".join([*unanswered, "No rental site has been read yet."]))
    if prepare:
        return {"prepared": True, "city": config["city"], "search": config["search"], "workplaces": matched, "problems": problems, "notes": notes,
                "people": config["search"]["residents"], "works_from_home": config["at_home"],
                "sites": sorted({s.get("name") or s["id"] for s in config.get("sources", []) if s.get("enabled")})}
    if ask["work"]:
        progress("workplaces", "done", "If one is in the wrong place, change it and give a fuller address")
    elif config["people"]:
        progress("workplaces", "done", "Using saved workplaces for " + ", ".join(str(p.get("name") or p["id"]) for p in config["people"]))
    else:
        progress("workplaces", "skipped", "None given")

    before = {row["id"] for row in store.listings()}
    outcome = gather(store, progress, **({"reading": reading} if reading else {}))
    problems += outcome["problems"]
    progress("rank", "running", "Ranking ...")
    value = cli.state(store)
    rows = home_rows(value)
    homes = [r for r in rows if not r["copy_of"]]  # One home on two sites counts once.
    passing = [r for r in homes if r["passes"] and not r["ruled_out"]]
    counts = tally(rows)
    untimed = counts["untimed"]
    progress("rank", "done", f"{len(passing)} of {_plural(len(homes), 'apartment')} fit every limit" + (f"; {might_fit_too(counts['to_check'])}" if counts["to_check"] else "") + (f"; {not_timed_yet(untimed)}" if untimed else ""))
    top, shown = [], set()
    to_check = [r for r in homes if r["to_check"] and not r["ruled_out"]]
    to_check.sort(key=lambda r: (ROOM_TAG in r["flags"], r["income_restricted"]))  # Whole homes open to everybody first.
    waiting = [r for r in homes if r["untimed"] and not r["ruled_out"]]
    for row in passing + to_check + waiting if passing or to_check else [r for r in homes if not r["ruled_out"]]:
        key = repost_key(row)
        if len(top) < 10 and (key is None or key not in shown):
            top.append(row)
            shown.add(key)
    return {
        "workspace": str(store.workspace), "city": config["city"], "currency": config["currency"], "search": config["search"],
        "status": "empty" if not rows else "partial" if problems else "ok",
        "workplaces": matched, "problems": problems, "notes": notes,
        "counts": {"homes": len(homes), "new": len([r for r in homes if r["id"] not in before]), "passing": len(passing), "to_check": counts["to_check"], "untimed": untimed,
                   "income_restricted": sum(r["income_restricted"] for r in passing + to_check)},
        "top": top,
    }


# --- Terminal ---------------------------------------------------------------------------------------------------------

def terminal_progress(out) -> Progress:
    numbers = {key: f"[{i}/{len(STAGES)}] {label}" for i, (key, label) in enumerate(STAGES, 1)}
    opened = set()

    def show(stage, status, message):
        if stage not in opened:
            opened.add(stage)
            print(numbers[stage], file=out, flush=True)
        if status == "running" and message.endswith("...") and stage in ("brief", "workplaces", "rank"):
            return  # Over in a moment; the line that follows says more.
        print(("  ! " if status == "warning" else "    ") + message, file=out, flush=True)

    return show


def _clip(text, width: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[:width - 3].rstrip() + "..."


def table(result: dict) -> str:
    """The top homes as plain text, readable in an 80-column terminal."""
    rows = result["top"]
    if not rows:
        return ("No apartments were found.\n"
                + "\n".join(f"  - {p}" for p in result["problems"])
                + ("\n" if result["problems"] else "")
                + "Add a local property manager or listings page in the app under Brief & sources, or loosen the limits and run find again.")
    names = [c["name"] for c in rows[0]["commutes"]]
    letters = {"transit": "t", "bike": "b", "walk": "w", "drive": "d"}
    widths = [max(6, min(10, len(n))) for n in names]
    several = (result["search"].get("residents") or 1) > 1
    shown, checking, untimed = (sum(bool(r[key]) for r in rows) for key in ("passes", "to_check", "untimed"))
    lines = [f"Top {shown} of {_plural(result['counts']['passing'], 'home')} that fit every limit"
             + (f", then {checking} that might" if checking else "") + (f", then {untimed} with no commute time yet" if untimed else "") if shown
             else f"No home is known to fit every limit. {_plural(result['counts']['to_check'], 'home')} might, once you check what the listing leaves out:" if checking
             else "No home is known to fit every limit. These come closest:" if result["counts"]["untimed"]
             else "No home fits every limit. These come closest:", ""]
    head = f"{'#':>2}  {'score':>5}  {'each' if several else 'rent':>7}  {'bd/ba':<7}" + "".join(f"  {_clip(n, w):>{w}}" for n, w in zip(names, widths)) + "  home"
    lines += [head, "-" * min(96, max(78, len(head) + 18))]
    room = max(24, 96 - len(head) + 4)
    for number, row in enumerate(rows, 1):
        def show(value):
            return "?" if value is None else f"{value:g}"
        cells = []
        for commute, width in zip(row["commutes"], widths):
            mode = "" if not commute["mode"] else "/".join(letters.get(m, "*") for m in commute["mode"].split("/"))
            text = ("none" if commute["status"] == "no_trip" else "?") if commute["minutes"] is None else f"{commute['minutes']}{mode}" + ("!" if commute["over"] else "")
            cells.append(f"  {text:>{width}}")
        rent = "?" if row["rent_each"] is None else _fmt_money(row["rent_each"], row["currency"])
        lines.append(f"{number:>2}  {row['score']:>5}  {rent:>7}  {show(row['bedrooms']) + '/' + show(row['bathrooms']):<7}"
                     + "".join(cells) + "  " + _clip(row["address"] if cli.names_a_street(row["address"]) else row["title"] or row["address"] or row["id"], room))
        if row["url"]:
            lines.append(" " * 11 + row["url"])
        remarks = [LISTING_FLAGS[flag] for flag in row["flags"]]
        if row["over_limits"]:
            remarks.append("over your limit on " + ", ".join(x.replace("_", " ") for x in row["over_limits"]))
        silent = [x.replace("_", " ") for x in row["unknown"] if x not in ("commute", "income_restricted", "short_stay", "per_bed")]
        if silent:
            remarks.append("not stated: " + ", ".join(silent))
        if row["approximate"] and any(c["minutes"] is not None for c in row["commutes"]):
            remarks.append(row["approximate_reason"].rstrip("."))
        for words, status in (("no trip found for ", "no_trip"), ("not timed for ", "unknown")):
            who = [c["name"] for c in row["commutes"] if c["status"] == status]
            if who:
                remarks.append(words + ", ".join(who))
        if remarks:
            lines.append(" " * 11 + "; ".join(remarks))
    if result["counts"]["untimed"]:
        lines += ["", f"{not_timed_yet(result['counts']['untimed'])}: the home could not be placed on the map, or the router did not answer. "
                      "They are in the app, below the timed ones."]
    held = result["counts"].get("income_restricted", 0) - sum(r["income_restricted"] for r in rows)
    if held > 0:
        lines += ["", f"{_plural(held, 'more home')} that might fit {'has' if held == 1 else 'have'} income limits or a waiting list. "
                      "If you might qualify, add --income-restricted include."]
    if names and any(c["minutes"] is not None for r in rows for c in r["commutes"]):
        lines += ["", "Minutes are each person's slower direction: t transit, b bike, w walk, d drive, * a mix, ! over their limit."]
    return "\n".join(lines)


def ask_missing(ask: dict, saved: dict | None, read=input) -> dict:
    """Ask a person at a terminal for what a first search still needs. Enter skips anything but the city."""
    ask = dict(ask)

    def question(text, check=None, required=False):
        while True:
            answer = read(text).strip()
            if not answer:
                if not required:
                    return None
                continue
            try:
                return check(answer) if check else answer
            except ValueError as exc:
                print(f"  {exc}")

    if saved:
        return ask
    if not ask.get("city"):
        ask["city"] = question("Which city? (for example Austin, TX) ", required=True)
    if ask.get("beds") is None:
        ask["beds"] = question("How many bedrooms at least? ", money)
    if ask.get("baths") is None:
        ask["baths"] = question("How many bathrooms at least? (Enter to skip) ", money)
    if ask.get("people") is None and not ask.get("work"):
        ask["people"] = question("How many people are splitting the rent? (Enter for one per bedroom) ", lambda v: int(money(v)))
    if ask.get("budget") is None and ask.get("max_rent") is None:
        ask["budget"] = question("Most each person can pay a month? (Enter to skip) ", money)
    if not ask.get("work"):
        print('Where does everyone need to get to? One per line, like "Alex: 500 W 2nd St, 35 min, transit". Enter when done.')
        ask["work"] = []
        while len(ask["work"]) < 20:
            line = question("  Person: ", lambda v: parse_work(v) and v)
            if not line:
                break
            ask["work"].append(line)
    return ask


__all__ = ["NeedsAnswer", "STAGES", "ask_missing", "gather", "home_rows", "locate", "parse_work", "run_find", "saved_search", "table", "terminal_progress"]
