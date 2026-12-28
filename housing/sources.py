"""Portable city source catalogs for fresh apartment collection."""

from __future__ import annotations

from copy import deepcopy
import importlib.resources
import importlib.util
import json
import re
from typing import Mapping

from .cities_meta import resolve_city_meta
from .collectors import SUPPORTED_ADAPTERS
from .managers import local_managers
from .portals import automatic_sources, browser_pages


_CITY_ALIASES = {
    "chicago": "chicago",
    "chicago il": "chicago",
    "chicago illinois": "chicago",
    "chicago il usa": "chicago",
    "chicago usa": "chicago",
    "chicago united states": "chicago",
}

def _city_slug(city: str) -> str:
    if not isinstance(city, str) or not city.strip():
        raise ValueError("city is required")
    normalized = re.sub(r"[^a-z0-9]+", " ", city.lower()).strip()
    if normalized in _CITY_ALIASES:
        return _CITY_ALIASES[normalized]
    first = re.sub(r"[^a-z0-9]+", " ", city.split(",")[0].lower()).strip()
    if first in _CITY_ALIASES:
        return _CITY_ALIASES[first]
    return re.sub(r"\s+", "-", normalized)


def _browser_portals(city: str) -> list[dict]:
    """Large portals that refuse plain requests, at this city's own search page, for the user's own browser."""
    meta = resolve_city_meta(city)
    if meta["country"] != "US" or not meta["region"]:
        return []
    return [
        {
            "id": f"{key}-assisted",
            "name": f"{name} {meta['name']}",
            "adapter": "assisted",
            "url": url,
            "enabled": False,
            "catalog_source": True,
            "browser_recipe": recipe,
            "permission_note": "Read in your own browser session; use at your own risk under the site's terms.",
            "assisted_reason": f"{name} does not answer ordinary HTTP collection. Capture it in a browser with your AI agent.",
            "max_pages": 1,
            "max_listings": 200,
            "search": {},
        }
        for key, name, recipe, url in browser_pages(meta["name"], meta["region"])
    ]


def _generic_catalog(city: str) -> dict:
    clean_city = city.strip()
    sources: list[dict] = []
    sources.extend([
        {
            "id": "homeharvest-optional",
            "name": "Optional Realtor rentals through HomeHarvest",
            "adapter": "homeharvest",
            "enabled": False,
            "catalog_source": True,
            "permission_note": "Optional open-source adapter; upstream access may fail and no proxy or challenge bypass is configured.",
            "max_pages": 1,
            "max_listings": 200,
            "search": {"location": clean_city},
        },
        {
            "id": "local-source-discovery",
            "name": f"Discover local {clean_city.split(',')[0].strip()} managers & portals",
            "adapter": "assisted",
            "enabled": False,
            "catalog_source": True,
            "permission_note": "Use Goldblum's setup-search skill or add local AppFolio, ManageBuilding, ShowMojo, JSON, or browser sources.",
            "assisted_reason": "Add local AppFolio, ManageBuilding, ShowMojo, or portal sources for this city via CLI, UI, or your AI agent.",
            "max_pages": 1,
            "max_listings": 1,
            "search": {},
        },
    ])
    return {
        "schema_version": "0.4",
        "city": clean_city,
        "scope_note": "Ready-to-run city portals where one is supported. Add local AppFolio, ManageBuilding, ShowMojo, JSON feeds, or browser-assisted portals for broader coverage.",
        "sources": sources,
    }


def _load(city: str) -> dict:
    slug = _city_slug(city)
    resource = importlib.resources.files("housing").joinpath("cities", f"{slug}.json")
    try:
        document = json.loads(resource.read_text(encoding="utf-8"))
    except FileNotFoundError:
        document = _generic_catalog(city)
    if not isinstance(document, dict) or not isinstance(document.get("sources"), list):
        raise ValueError(f"Invalid source catalog for {city!r}")
    known = {source.get("url") for source in document["sources"]} | {source.get("id") for source in document["sources"]}
    document["sources"][:0] = [source for source in local_managers(city) if not {source["url"], source["id"]} & known]
    # A hand-written city catalog adds to the automatic portals and wins on a shared id or adapter.
    listed = {source.get("id") for source in document["sources"]} | {
        source.get("adapter") for source in document["sources"] if source.get("enabled")
    }
    document["sources"] = [
        source for source in automatic_sources(city)
        if source["id"] not in listed and source["adapter"] not in listed
    ] + document["sources"]
    recipes = {source.get("browser_recipe") for source in document["sources"]}
    ids = {source.get("id") for source in document["sources"]}
    end = len(document["sources"]) - (document["sources"][-1:] and document["sources"][-1]["id"] == "local-source-discovery")
    document["sources"][end:end] = [
        source for source in _browser_portals(city) if source["browser_recipe"] not in recipes and source["id"] not in ids
    ]
    if importlib.util.find_spec("homeharvest") and resolve_city_meta(city)["country"] in ("US", "CA"):
        for source in document["sources"]:
            if source.get("adapter") == "homeharvest":
                source["enabled"] = True
    required = {
        "id", "adapter", "enabled", "permission_note", "max_pages", "max_listings", "search",
    }
    seen: set[str] = set()
    for index, source in enumerate(document["sources"]):
        if not isinstance(source, dict):
            raise ValueError(f"Catalog source {index} must be an object")
        missing = sorted(required - source.keys())
        if missing:
            raise ValueError(f"Catalog source {index} is missing: {', '.join(missing)}")
        if source["id"] in seen:
            raise ValueError(f"Duplicate catalog source id: {source['id']}")
        seen.add(source["id"])
        if source["adapter"] not in SUPPORTED_ADAPTERS:
            raise ValueError(f"Unsupported catalog adapter: {source['adapter']}")
        if source["adapter"] not in ("homeharvest", "assisted") and not source.get("url"):
            raise ValueError(f"Catalog source {source['id']} requires a URL")
        if source.get("catalog_source") is not True:
            raise ValueError(f"Catalog source {source['id']} must set catalog_source=true")
        if not isinstance(source["search"], dict):
            raise ValueError(f"Catalog source {source['id']} search must be an object")
    return document


def source_catalog(city: str) -> list[dict]:
    """Return all known runnable, optional, and assisted sources for a city."""
    if not city or not str(city).strip():
        return []
    return deepcopy(_load(city)["sources"])


def default_sources(city: str, search: Mapping[str, object] | None = None) -> list[dict]:
    """Return enabled runnable sources with a shared search overlaid.

    Source URLs define geography; the shared search filters only known facts.
    Unknown square footage and other unknown facts remain in the review queue.
    """

    if search is not None and not isinstance(search, Mapping):
        raise ValueError("search must be an object")
    if not city or not str(city).strip():
        return []
    result: list[dict] = []
    for source in source_catalog(city):
        if source.get("enabled") is not True:
            continue
        combined = dict(source.get("search", {}))
        if search:
            combined.update({key: value for key, value in search.items() if value is not None})
        source["search"] = combined
        result.append(source)
    return result


__all__ = ["default_sources", "source_catalog"]
