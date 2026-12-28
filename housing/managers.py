"""Shared lists of local property managers: one text file per city, one manager per line.

A line is a name, which may be left out, and the link to that manager's rentals page:

    North Steppe Realty https://northsteppe.appfolio.com/listings

``goldblum sources test`` checks a list the way a search would read it.
"""

from __future__ import annotations

from functools import lru_cache
import importlib.resources
from pathlib import Path
import re
from typing import Callable
from urllib.parse import urlsplit

from .cities_meta import _norm, distance_km, resolve_city_meta

NEARBY_KM = 60
_TOWN = re.compile(r"([A-Za-z][A-Za-z .'-]*?),?\s+([A-Z]{2})\b")
_PERMISSION = "Public rentals page of a local property manager, shared by a Goldblum user; use at your own risk."
_READABLE = "Goldblum can read links from appfolio.com, managebuilding.com and showmojo.com"


def city_file(city: str) -> str | None:
    """The file name for a city: "St. Louis, MO" is st-louis-mo.txt and "Leeds, UK" is leeds-gb.txt."""
    meta = resolve_city_meta(city)
    if not meta["matched"] or not meta["name"] or not meta["country"]:
        return None
    place = meta["region"] if meta["country"] in ("US", "CA") else meta["country"]
    if not place:
        return None
    words = _norm(f"{meta['name']} {place}").split()
    return "-".join("st" if word == "saint" else word for word in words) + ".txt"


def read_link(link: str) -> tuple[str, str, str]:
    """Turn any page of a manager's rentals site into (adapter, listings address, source id)."""
    parts = urlsplit(link)
    host = (parts.hostname or "").lower()
    tenant, _, site = host.partition(".")
    if site == "appfolio.com" and tenant != "www":
        return "appfolio", f"https://{host}/listings/listings", f"{tenant}-appfolio"
    if site == "managebuilding.com" and tenant != "www":
        return "managebuilding", f"https://{host}/Resident/public/rentals", f"{tenant}-managebuilding"
    if host in ("showmojo.com", "www.showmojo.com"):
        first = parts.path.strip("/").split("/")[0]
        if re.fullmatch(r"[0-9a-f]{10}", first):
            return "showmojo", f"https://showmojo.com/{first}/l", f"showmojo-{first}"
        raise ValueError("this ShowMojo link is not a manager's whole list, which looks like showmojo.com/0e761160d2/l")
    raise ValueError(f"{_READABLE}, not {host or link}")


def _short(url: str) -> str:
    parts = urlsplit(url)
    return parts.netloc + parts.path.removesuffix("/l") if parts.netloc == "showmojo.com" else parts.netloc


def read_list(text: str) -> tuple[list[dict], list[str]]:
    """Read one city's list into sources, plus what is wrong with it, line by line."""
    sources: list[dict] = []
    problems: list[str] = []
    seen: dict[str, int] = {}
    for number, line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"(.*?)[\s,|:]*(https?://\S+)", line)
        if not match:
            problems.append(f"line {number}: end the line with the manager's link, which starts with https://")
            continue
        name, link = match.groups()
        try:
            adapter, url, source_id = read_link(link)
        except ValueError as exc:
            problems.append(f"line {number}: {exc}")
            continue
        if source_id in seen:
            problems.append(f"line {number}: this manager is already on line {seen[source_id]}")
            continue
        seen[source_id] = number
        sources.append({
            "id": source_id, "name": name or _short(url), "adapter": adapter, "url": url, "enabled": True, "catalog_source": True,
            "permission_note": _PERMISSION, "max_pages": 4, "max_listings": 1000, "max_requests": 8, "search": {},
        })
    if not sources and not problems:
        problems.append("the list is empty")
    return sources, problems


@lru_cache(maxsize=32)
def _bundled(name: str) -> str:
    try:
        return importlib.resources.files("housing").joinpath("cities", "managers", name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def local_managers(city: str) -> list[dict]:
    """The shared list for a city. A bad line is skipped, so it can't stop anyone's search."""
    name = city_file(city)
    return [{**source, "near_city": city} for source in read_list(_bundled(name))[0]] if name else []


def _nearby(row: dict, home: dict) -> bool | None:
    """Whether a listing is in or around the city, from its pin or the town in its address. None when neither says."""
    lat, lon = row.get("lat"), row.get("lon")
    address = str(row.get("address") or "")
    town = _TOWN.findall(address)[-1:]
    if lat is None and town:
        words = town[0][0].split()
        for start in range(len(words)):  # "Oak St Westerville OH" has no comma, so look for the longest known town.
            place = resolve_city_meta(f"{' '.join(words[start:])}, {town[0][1]}")
            if place["lat"] is not None:
                lat, lon = place["lat"], place["lon"]
                break
    if lat is None or home["lat"] is None:
        return True if not town and home["name"].lower() in address.lower() else None
    return distance_km(lat, lon, home["lat"], home["lon"]) <= NEARBY_KM


def without_other_cities(rows: list[dict], city: str) -> list[dict]:
    """Many managers put several cities on one page. Leave out what is clearly in another one."""
    home = resolve_city_meta(city)
    return [row for row in rows if _nearby(row, home) is not False]


def check_list(path: Path, say: Callable[[str], None] = print, collect: Callable[[dict], dict] | None = None) -> bool:
    """Check one city's list: its name, its lines, then every manager's live page. True when all is well."""
    from .collectors import collect_source
    collect = collect or collect_source
    city = path.stem.replace("-", " ").title()
    home, expected = resolve_city_meta(city), city_file(city)
    say(f"{path.name}")
    if expected != path.name:
        say(f"  FIX  the file name: use the city and state, like columbus-oh.txt{f' (try {expected})' if expected else ''}")
        return False
    sources, problems = read_list(path.read_text(encoding="utf-8"))
    for problem in problems:
        say(f"  FIX  {problem}")
    good = not problems
    for source in sources:
        result = collect(source)
        rows = result.get("listings") or []
        near = sum(_nearby(row, home) is True for row in rows)
        if near:
            say(f"  OK   {source['name']}: {len(rows)} listings, {near} in or near {home['name']}")
        elif rows:
            good = False
            say(f"  FIX  {source['name']}: {len(rows)} listings, but none within {NEARBY_KM} km of {home['name']}")
        elif result.get("status") == "empty":
            say(f"  OK   {source['name']}: the page works, with nothing for rent today")
        else:
            good = False
            reason = str(result.get("message"))
            if reason.startswith("No recognized listing cards"):
                reason = "Goldblum finds no apartments on this page. Open it, and drop the line if you see none either"
            say(f"  FIX  {source['name']}: {reason} ({source['url']})")
    return good


def check_lists(paths: list[Path], say: Callable[[str], None] = print) -> bool:
    """Check the lists given, or every bundled one."""
    if not paths:
        paths = sorted(Path(str(importlib.resources.files("housing").joinpath("cities", "managers"))).glob("*.txt"))
    return all([check_list(path, say) for path in paths])


__all__ = ["city_file", "local_managers", "read_link", "read_list", "check_list", "check_lists", "without_other_cities"]
