"""Read every listing in a city, with no size or rent limit, and write it down as plain facts to filter later."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
import time
from typing import Callable
from urllib.parse import urlencode

from .adverts import ROOM_TAG
from .cities_meta import resolve_city_meta
from .collectors import _fetch_url, collect_source
from .managers import without_other_cities
from .portals import locate_us_rows
from .search import listing_flags
from .sources import source_catalog
from .store import duplicate_groups

BOUNDARY = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Places_CouSub_ConCity_SubMCD/MapServer/4/query"
FRESH = timedelta(hours=24)
FACTS = ("address", "unit", "lat", "lon", "rent", "total_monthly_cost", "bedrooms", "bathrooms", "sqft", "available_date", "pets", "parking")
KINDS = {"floorplan": "one size in a building, from its lowest price", "property": "a building shown only as a range", "unit": "one home"}
SITE_NAMES = {"apartmentlist": "Apartment List", "rentable": "Rentable", "affordablehousing": "AffordableHousing.com", "craigslist": "Craigslist",
              "zumper": "Zumper", "domu": "Domu", "redfin": "Redfin", "apartments": "Apartments.com", "rentcafe": "RentCafe", "zillow": "Zillow"}

# Its pages say "available now" for years: of 40 homes found only there, 16 were posted over a year ago (Chicago, December 28, 2026).
OFTEN_OLD = {"AffordableHousing.com"}


def often_old(home: dict) -> bool:
    """Whether a home is only on a site that leaves old ads up, so nothing else says it is still for rent."""
    return {link["site"] for link in home["links"]} <= OFTEN_OLD


def city_limits(city: str, folder) -> list | None:
    """The city's legal boundary from the US Census as rings of (lon, lat), kept in the workspace; None outside the US."""
    meta = resolve_city_meta(city)
    if meta["country"] != "US" or meta["lat"] is None:
        return None
    saved = folder / "city-limits.json"
    if saved.exists():
        kept = json.loads(saved.read_text(encoding="utf-8"))
        if kept["city"] == city:
            return kept["rings"]
    query = urlencode({"geometry": f"{meta['lon']},{meta['lat']}", "geometryType": "esriGeometryPoint", "inSR": 4326,
                       "spatialRel": "esriSpatialRelIntersects", "outFields": "NAME", "outSR": 4326, "f": "geojson"})
    answer = _fetch_url(f"{BOUNDARY}?{query}", 60, accept="application/json")
    shapes = [f["geometry"] for f in json.loads(answer.body or b"{}").get("features", []) if f["properties"]["NAME"].lower().startswith(meta["name"].lower())]
    if not shapes:
        return None
    rings = [ring for shape in shapes for part in (shape["coordinates"] if shape["type"] == "MultiPolygon" else [shape["coordinates"]]) for ring in part]
    saved.write_text(json.dumps({"city": city, "rings": rings}), encoding="utf-8")
    return rings


def inside(lat: float, lon: float, rings: list) -> bool:
    """Whether a point is in the city. A hole, such as a town the city surrounds, counts as outside."""
    crossings = False
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                crossings = not crossings
    return crossings


def in_city(row: dict, city: str, rings: list | None) -> bool | None:
    """From the pin, else the town in the address. None when neither says."""
    if rings and row.get("lat") is not None and row.get("lon") is not None:
        return inside(row["lat"], row["lon"], rings)
    town = re.search(r",\s*([A-Za-z .'-]+),?\s+[A-Z]{2}\b", str(row.get("address") or ""))
    return town.group(1).strip().lower() == resolve_city_meta(city)["name"].lower() if town else None


def collect_city(store, city: str, say: Callable[[str], None] = print) -> dict:
    """Read each plain site to its end, saving every page. A run that stopped carries on where it was for a day."""
    path = store.workspace / "whole-city.json"
    progress = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    now = datetime.now(timezone.utc)

    def save():
        path.write_text(json.dumps(progress, indent=1), encoding="utf-8")

    for source in [s for s in source_catalog(city) if s.get("enabled") is True and s["adapter"] != "homeharvest"]:
        had = progress.get(source["id"]) or {}
        recent = had.get("started") and now - datetime.fromisoformat(had["started"]) < FRESH
        if recent and had.get("status") in ("success", "empty"):
            continue
        entry = progress[source["id"]] = had if recent and had.get("left") else {"started": now.isoformat(), "rows": 0, "seconds": 0}
        begun, waiting = time.monotonic(), []

        def keep(rows, left):
            entry["left"] = left
            waiting.extend(rows)
            if len(waiting) >= 500:
                store.import_rows(waiting)
                entry["rows"] += len(waiting)
                waiting.clear()
                save()

        result = collect_source(source, whole_city=True, pending=entry.get("left") or None, on_page=keep)
        rows = result.get("listings") or []
        if source.get("near_city"):
            rows = without_other_cities(rows, source["near_city"])
            waiting = [row for row in waiting if row in rows]
        locate_us_rows(rows)
        if rows:
            store.import_rows(rows if source["adapter"] in ("apartmentlist", "rentable", "affordablehousing", "appfolio", "managebuilding", "showmojo") else waiting or rows[:1])
        entry["rows"] += len(waiting)
        entry.update(status=result["status"], message=(result.get("errors") or [""])[-1], seconds=round(entry["seconds"] + time.monotonic() - begun))
        save()
        say(f"{source['name']}: {len(rows):,} listings ({result['status']}{', ' + entry['message'] if entry['message'] else ''})")
    return progress


def _site(row: dict) -> str:
    return SITE_NAMES.get(str(row["source"]).split("-")[0], "the manager's own site")


def snapshot(rows: list[dict], city: str, rings: list | None, first_seen: dict | None = None) -> tuple[list[dict], dict]:
    """One record per home, holding facts only, with every site it was found on; and the counts behind it."""
    judged = [(row, in_city(row, city, rings)) for row in rows]
    kept = [row for row, answer in judged if answer]
    by_id = {row["id"]: row for row in kept}
    groups = duplicate_groups(kept)
    grouped = {i for group in groups for i in group}
    homes, by_site, shared = [], {}, 0
    for group in [*groups, *([i] for i in by_id if i not in grouped)]:
        # The most exact copy leads, and the others only fill in what it leaves out.
        copies = sorted((by_id[i] for i in group), key=lambda r: (r["grain"] in ("floorplan", "property"), not r.get("unit"), -sum(r.get(f) is not None for f in FACTS)))
        home = {fact: next((c[fact] for c in copies if c.get(fact) is not None), None) for fact in FACTS}
        home |= {key: copies[0][key] for key in ("id", "source", "source_id", "grain")}
        home["flags"] = sorted({flag for c in copies for flag in listing_flags(c)})
        home["links"] = [{"site": _site(c), "source": c["source"], "url": c["url"], "rent": c["rent"]} for c in copies]
        home["last_seen"] = max(c["observed_at"] for c in copies)
        home["first_seen"] = min((first_seen or {}).get(c["id"], c["observed_at"]) for c in copies)
        homes.append(home)
        if ROOM_TAG in home["flags"]:
            continue  # Kept in the list, but one room is not an apartment, so no count below includes it.
        sites = {link["site"] for link in home["links"]}
        shared += len(sites) > 1
        for site in sites:
            entry = by_site.setdefault(site, {"homes": 0, "only_here": 0})
            entry["homes"] += 1
            entry["only_here"] += len(sites) == 1
    rooms = sum(ROOM_TAG in home["flags"] for home in homes)
    apartments = [home for home in homes if ROOM_TAG not in home["flags"] and not often_old(home)]
    kinds = [KINDS.get(home["grain"], "an ad, exact home not stated") for home in apartments]
    return homes, {"city": city, "raw_rows": len(rows), "rows_in_city": len(kept), "rows_place_unknown": sum(a is None for _, a in judged),
                   "unique": len(apartments), "rooms": rooms, "maybe_old": len(homes) - rooms - len(apartments), "on_more_than_one_site": shared, "by_site": by_site,
                   "by_kind": {kind: kinds.count(kind) for kind in sorted(set(kinds))},
                   "states": {fact: sum(h[fact] is not None for h in apartments) for fact in FACTS}}


def app_rows(homes: list[dict]) -> list[dict]:
    """A snapshot's homes as listings the app can open, one for each home."""
    return [{**{key: home[key] for key in (*FACTS, "id", "source", "source_id", "grain")}, "url": home["links"][0]["url"], "amenities": home["flags"],
             "observed_at": home["last_seen"], "parser_version": "city-snapshot-v1"} for home in homes]


__all__ = ["app_rows", "city_limits", "collect_city", "in_city", "inside", "often_old", "snapshot"]
