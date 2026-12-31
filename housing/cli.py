"""The same bounded commands serve humans and coding agents."""
from __future__ import annotations

import argparse
import importlib.resources
import json
import math
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from .cities_meta import resolve_city_meta
from .config import default_config, load_config, save_config
from .ranking import WEIGHT_PRESETS, score_all
from .recheck import recheck_listings
from .search import assess, effective_monthly_cost, names_a_street, summarize, validate_search
from .picks import code_of, load_picks, read_message, save_picks
from .share import render_share_html
from .store import PIPELINE_STAGES, PIPELINE_TIERS, Store, duplicate_groups, export_csv, read_listings, share_baths, share_photos, share_trips, validate_listing


def print_json(value, *, file=None):
    print(json.dumps(value, indent=2, allow_nan=False), file=file or sys.stdout)


def _origins(listings) -> dict:
    return {str(row["id"]): [row["lat"], row["lon"]] for row in listings if row.get("lat") is not None}


FAILED = "routing_request_failed"


def _saved_routes(store) -> dict:
    path = store.workspace / "routes.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"results": [], "status": "not_run"}


def commute_asked(config) -> bool:
    """Whether anybody has a workplace they go to."""
    return any(d.get("days_per_week", 1) for p in config.get("people", []) for d in p.get("destinations") or [])


def _write_private(path, value) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    if os.name == "posix":
        temp.chmod(0o600)
    temp.replace(path)


def _commute_problem(store, config, routes, waiting) -> str | None:
    """Why some homes have no commute time, if the last attempt failed. Kept on disk so a reload still explains it.

    ``waiting`` are the homes that only lack a commute. A home already out on rent or size is not worth a warning.
    """
    from .routing import config_fingerprint
    try:
        saved = json.loads((store.workspace / "commute-problem.json").read_text(encoding="utf-8"))
        if saved["config_fingerprint"] == config_fingerprint(config):
            return str(saved["message"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    failed = len(waiting & {str(r["listing_id"]) for r in routes.get("results") or [] if r.get("unavailable_reason") == FAILED})
    if not failed:
        return None
    homes = f"{failed} apartment{'' if failed == 1 else 's'}"
    if any("reached today's limit" in w for w in routes.get("warnings") or []):
        return f"Today’s commute lookups ran out with {homes} still to time. Search again tomorrow to finish."
    return f"The commute service did not answer for {homes}. Search again to try once more."


def current_routes(listings, config, routes) -> dict:
    """Saved commutes that still apply: all of them, or those of homes that have not moved since."""
    from .routing import config_fingerprint, routes_match
    if not routes.get("results") or routes_match(listings, config, routes):
        return routes
    timed = routes.get("origins")
    if isinstance(timed, dict) and routes.get("config_fingerprint") == config_fingerprint(config):
        here = _origins(listings)
        kept = [r for r in routes["results"] if timed.get(str(r["listing_id"])) == here.get(str(r["listing_id"]), "moved")]
        if kept:
            waiting = len(here) - len({str(r["listing_id"]) for r in kept})
            return {**routes, "results": kept, "status": "partial",
                    "message": f"{waiting} home{'' if waiting == 1 else 's'} not timed yet. Run goldblum route to add them."}
    return {"results": [], "status": "stale", "message": "Someone’s workplace or way of travelling has changed since commutes were timed. Search again to time them."}


def off_the_list(listing: dict) -> bool:
    """Taken out by hand, or gone from its site."""
    pipeline = listing.get("pipeline") or {}
    return ((listing.get("annotation") or {}).get("status") == "rejected" or pipeline.get("stage") == "dropped"
            or pipeline.get("live_status") == "unavailable")


def _open_homes(listings: list[dict], scored: list[dict]) -> list[dict]:
    """One listing for each home still in the running, so that every count in the app and the commands is of homes, not ads."""
    leads = {item["listing_id"] for item in scored if item["group_lead"] == item["listing_id"]}
    return [row for row in listings if str(row["id"]) in leads and not off_the_list(row)]


def state(store):
    config = load_config(store.workspace)
    listings = store.review_listings()
    groups = duplicate_groups(listings)
    share_baths(listings, groups)
    share_photos(listings, groups)
    routes = current_routes(listings, config, _saved_routes(store))
    if routes.get("results"):
        routes = {**routes, "results": share_trips(listings, routes["results"], groups, FAILED)}
    from .routing import rank_listings
    # With nothing timed yet every home is listed as not timed, never as one that passes.
    rankings = rank_listings(listings, config.get("people", []), routes) if routes.get("results") or commute_asked(config) else []
    rank_by_id = {str(r["listing_id"]): r for r in rankings if isinstance(r, dict)}
    for listing in listings:
        listing["search"] = assess(listing, config.get("search", {}), rank_by_id.get(str(listing["id"])))
        listing["effective_monthly_cost"] = effective_monthly_cost(listing)
    scored = score_all(listings, config, rankings)
    waiting = {str(row["id"]) for row in _open_homes(listings, scored)
               if row["search"]["eligible"] and "commute" in row["search"]["needs_check"]}
    from .sources import source_catalog
    from .assisted import plan
    city = config.get("city", "")
    return {
        "listings": listings,
        "config": config,
        "routes": routes,
        "rankings": rankings,
        "commute_problem": _commute_problem(store, config, routes, waiting) if rankings else None,
        "scored": scored,
        "weight_presets": WEIGHT_PRESETS,
        "pipeline_stages": list(PIPELINE_STAGES),
        "events": store.events(limit=40),
        "picks": load_picks(store),
        "status": store.status(),
        "search_summary": summarize(_open_homes(listings, scored), config.get("search", {}), rankings),
        "duplicate_groups": groups,
        "source_catalog": source_catalog(city) if city else [],
        "collection_plan": plan(store),
    }


def picks_command(store, args) -> dict:
    """Save one or more people's picks, or list what everyone has sent."""
    if args.name is not None:
        if args.codes is None:
            raise ValueError("Give --codes with --name")
        return {"saved": [save_picks(store, args.name, re.findall(r"[0-9a-f]{6}", args.codes))]}
    if args.message:
        text = sys.stdin.read() if args.message == "-" else args.message
        return {"saved": [save_picks(store, name, codes) for name, codes in read_message(text)]}
    titles = {str(row["id"]): row.get("title") or row.get("address") for row in store.review_listings()}
    return {"picks": {name: [{"code": code_of(i), "id": i, "title": titles.get(i, "No longer listed")} for i in ids]
                      for name, ids in load_picks(store).items()}}


def setup(store, city, search, include_sources=True, *, timezone=None, currency=None):
    from .sources import default_sources
    config = load_config(store.workspace)
    prev_city = config.get("city", "")
    clean_city = str(city or "").strip()
    config["city"] = clean_city
    meta = resolve_city_meta(clean_city)
    if timezone:
        config["timezone"] = timezone
    elif clean_city and (clean_city.lower() != prev_city.lower() or not config.get("timezone")):
        config["timezone"] = meta["timezone"]
    if currency:
        config["currency"] = currency.strip().upper()
    elif clean_city and (clean_city.lower() != prev_city.lower() or not config.get("currency")):
        config["currency"] = meta["currency"]
    # The app's form does not show this choice, so saving the form must not reset it.
    kept = {k: v for k, v in (config.get("search") or {}).items() if k == "income_restricted"}
    config["search"] = validate_search({**kept, **(search or {})})
    config.setdefault("routing", {"engine": "transitous"})
    if include_sources and clean_city:
        defaults = default_sources(clean_city, config["search"])
        generated = {s["id"] for s in defaults}
        same_city = clean_city.lower() == prev_city.lower()
        if same_city:  # Saving the same search again keeps sources the household switched on or off.
            switched_off = {s["id"] for s in config.get("sources", []) if s.get("enabled") is False}
            for source in defaults:
                source["enabled"] = source["id"] not in switched_off
        custom = [s for s in config.get("sources", []) if s["id"] not in generated and (same_city or not s.get("catalog_source"))]
        config["sources"] = defaults + custom
    save_config(store.workspace, config)
    return {"saved": True, "city_meta": meta, "config": config}


def _km_apart(a, b) -> float:
    lat = math.radians((a[0] + b[0]) / 2)
    return 111.32 * math.hypot(a[0] - b[0], (a[1] - b[1]) * math.cos(lat))


def geocode_listings(store, limit=25, provider="auto"):
    from .geocode import geocode_any
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("Geocode limit must be between 1 and 100")
    config = load_config(store.workspace)
    city = config.get("city", "")
    currency = config.get("currency", "USD")
    center = config.get("center")
    updated, unresolved, lookups = [], [], {}
    providers_used = set()
    new_lookups = skipped = 0
    unplaced = [row for row in store.listings() if row.get("lat") is None and row.get("address")]
    waiting = [row for row in unplaced if names_a_street(row["address"])]
    unresolved += [{"id": row["id"], "reason": "The listing names only an area, not a street"} for row in unplaced if not names_a_street(row["address"])]
    # Homes that fit the brief are looked up first, in case the limit is reached.
    waiting.sort(key=lambda row: not assess(row, config.get("search", {}))["eligible"])
    for row in waiting:
        address = row["address"]
        if city and city.split(",")[0].strip().lower() not in address.lower():
            address += ", " + city
        if address not in lookups:
            if new_lookups >= limit:
                skipped += 1
                continue
            try:
                res = geocode_any(address, store.workspace / "geocodes", city=city, currency=currency, provider=provider)
                new_lookups += not res.get("cached")
                matches = res.get("matches", [])
                if isinstance(center, list) and len(center) == 2:  # A same-named street in another state is not a match.
                    matches = [m for m in matches if _km_apart(center, (m["lat"], m["lon"])) <= 150]
                lookups[address] = matches
                if res.get("provider"):
                    providers_used.add(res["provider"])
            except (ValueError, RuntimeError, OSError) as exc:
                new_lookups += 1
                lookups[address] = []
                unresolved.append({"id": row["id"], "reason": str(exc)})
                continue
        matches = lookups[address]
        if matches:
            row.update(lat=matches[0]["lat"], lon=matches[0]["lon"])
            updated.append(row)
        else:
            unresolved.append({"id": row["id"], "reason": "No address match"})
    if updated:
        store.import_rows(updated)
    return {
        "provider": ", ".join(sorted(providers_used)) or ("US Census" if provider == "census" else "US Census / Nominatim"),
        "addresses_checked": len(lookups),
        "listings_updated": len(updated),
        "over_limit": skipped,
        "unresolved": unresolved,
        "note": "Estimated address locations; review map before routing.",
    }


# With fewer homes than this left after rent and size, near misses are timed too, so there is something to compare.
MIN_TIMED = 60


def route(store, only_new=False, progress=None):
    """Time every home, or with ``only_new`` just those without a saved commute that rent and size have not ruled out.

    A home whose request failed counts as not timed, so every later run asks again.
    """
    from . import routing
    config = load_config(store.workspace)
    problem = store.workspace / "commute-problem.json"
    try:
        payload = _time_homes(store, config, only_new, progress)
    except Exception as exc:
        _write_private(problem, {"at": datetime.now(timezone.utc).isoformat(), "config_fingerprint": routing.config_fingerprint(config),
                                 "message": f"Commutes could not be timed: {exc}"})
        raise
    # The app may have changed a workplace while this ran. Then these times answer an old question, so they are not saved.
    if routing.config_fingerprint(load_config(store.workspace)) != routing.config_fingerprint(config):
        return {**payload, "saved": False,
                "warnings": [*(payload.get("warnings") or []), "The search changed while commutes were being timed, so these times were not saved. Run it again."]}
    _write_private(store.workspace / "routes.json", payload)
    problem.unlink(missing_ok=True)
    return payload


def _worth_timing(row, search) -> bool:
    """Homes inside every limit, and those a little over on rent alone: a short commute may be worth the difference."""
    from .collectors import CLOSE_RENT
    verdict = assess(row, search)
    limit, cost = search.get("max_rent"), effective_monthly_cost(row)
    return verdict["eligible"] or (verdict["excluded"] == ["rent"] and bool(limit) and cost is not None and cost <= limit * CLOSE_RENT)


def _trip(row) -> tuple:
    return str(row["listing_id"]), row["person_id"], row["destination_id"], row["mode"]


def _time_homes(store, config, only_new, progress):
    from . import routing
    listings = store.listings()
    saved = _saved_routes(store)
    known = (current_routes(listings, config, saved).get("results") or []
             if saved.get("preference_fingerprint") == routing._preference_fingerprint(config) else [])
    known = share_trips(listings, known, duplicate_groups(listings), FAILED)
    kept, asked = [], listings
    if only_new and not (config.get("routing") or {}).get("listing_ids"):
        failed = {str(r["listing_id"]) for r in known if r.get("unavailable_reason") == FAILED}
        complete = {r["listing_id"] for r in routing.rank_listings(listings, config.get("people", []), {"results": known})
                    if not r["untimed_people"]} - failed
        asked = [row for row in listings if str(row["id"]) not in complete and row.get("lat") is not None]
        fits = {str(row["id"]): _worth_timing(row, config.get("search", {})) for row in asked}
        asked.sort(key=lambda row: not fits[str(row["id"])])
        asked = asked[:max(sum(fits.values()), MIN_TIMED - len(complete))]
        asked = asked[:int((config.get("routing") or {}).get("max_origins") or routing.DEFAULT_ROUTING["max_origins"])]
        again = {str(row["id"]) for row in asked}
        kept = [r for r in known if str(r["listing_id"]) not in again]
    if kept and not asked:
        payload = {**saved, "results": kept}
    else:
        payload = routing.compute_routes(asked, config, store.workspace / "routing", progress=progress)
        # A request that failed says nothing, so it never replaces an answer for the same trip.
        answers = {_trip(r): r for r in known if r.get("unavailable_reason") != FAILED}
        payload["results"] = kept + [answers.get(_trip(r), r) if r.get("unavailable_reason") == FAILED else r for r in payload["results"]]
        if any(r.get("mode") == "transit" and r.get("available") and not r.get("on_foot") for r in kept):  # The timetable is fine.
            payload["warnings"] = [w for w in payload.get("warnings") or [] if w != routing.NO_TIMETABLE]
    if only_new:
        payload["request_fingerprint"] = routing.request_fingerprint(listings, config)
    valid = sum(bool(r.get("roundtrip_valid")) for r in payload["results"])
    payload["summary"] = {**payload.get("summary", {}), "result_count": len(payload["results"]), "available_roundtrips": valid,
                          "unavailable_roundtrips": len(payload["results"]) - valid,
                          "origin_count": len({r["listing_id"] for r in payload["results"]})}
    payload["status"] = "success" if valid == len(payload["results"]) else "partial"
    timed = {str(r["listing_id"]) for r in payload["results"]}
    payload["origins"] = {key: value for key, value in _origins(listings).items() if key in timed}
    return payload


def _worth_storing(rows, latest: dict) -> list[dict]:
    """Drop rows seen unchanged in the last 12 hours, and keep a location already looked up for the same address.

    A search checked every half hour would otherwise store every home 48 times a day and hide each price change
    behind the next identical sighting.
    """
    ignored = {"observed_at", "source_content_sha256", "parser_version", "photo_url"}
    kept = []
    for raw in rows:
        row = validate_listing(raw)
        old = latest.get(row["id"])
        if old:
            if row["lat"] is None and old["lat"] is not None and row["address"] == old["address"]:
                row.update(lat=old["lat"], lon=old["lon"])
            age = datetime.fromisoformat(row["observed_at"]) - datetime.fromisoformat(old["observed_at"])
            first_photo = row["photo_url"] and not old.get("photo_url")
            if age.total_seconds() < 12 * 3600 and not first_photo and all(row[k] == old.get(k) for k in row if k not in ignored):
                continue
        kept.append(row)
    return kept


def _collect_one(source, settings=None) -> dict:
    from .collectors import collect_source
    from .managers import without_other_cities
    from .portals import locate_us_rows
    try:
        result = collect_source(source, settings=settings)
        if source.get("near_city"):
            result["listings"] = without_other_cities(result.get("listings") or [], source["near_city"])
        if source.get("adapter") in ("appfolio", "managebuilding", "showmojo"):
            # A manager can have hundreds of addresses, far past the limit on looking them up one at a time.
            locate_us_rows(result.get("listings") or [])
        return result
    except Exception as exc:  # One broken source must not lose the others.
        return {"status": "error", "message": f"{type(exc).__name__}: {exc}", "requests": 0, "listings": []}


def collect(store, only=None, progress=None):
    """Collect enabled sources, several sites at once but never two requests at once to the same site."""
    config = load_config(store.workspace)
    sources = config.get("sources", [])
    if only and not any(s["id"] == only for s in sources):
        raise ValueError(f"Unknown source: {only}")
    chosen = [
        {**source, "search": {**source.get("search", {}), **config.get("search", {})}}
        for source in sources
        if source.get("enabled", False) and (not only or source["id"] == only)
    ]
    settings = config.get("collection")
    by_site: dict[str, list[dict]] = {}
    for source in chosen:
        site = ".".join((urlsplit(str(source.get("url") or "")).hostname or source["adapter"]).split(".")[-2:])
        by_site.setdefault(site, []).append(source)
    done = {}
    latest = {row["id"]: row for row in store.listings(ad_pages=False)} if chosen else {}

    def record(source, result):
        rows = result.get("listings", [])
        # Import transaction validates all rows before writing any observation.
        try:
            rows = _worth_storing(rows, latest)
            imported = store.import_rows(rows) if rows else {"observations_added": 0}
        except ValueError as exc:
            result = {"status": "error", "message": f"Invalid adapter output: {exc}", "requests": result.get("requests", 0), "listings": []}
            imported = {"observations_added": 0}
        store.record_run(source["id"], result)
        done[source["id"]] = {"source": source["id"], **{k: v for k, v in result.items() if k != "listings"}, **imported}
        if progress:
            progress(source, {**done[source["id"]], "homes": len(result.get("listings", []))})

    if len(by_site) == 1:
        for source in chosen:
            record(source, _collect_one(source, settings))
    elif by_site:
        results: queue.SimpleQueue = queue.SimpleQueue()

        def one_site(group):
            for source in group:
                results.put((source, _collect_one(source, settings)))

        pool = ThreadPoolExecutor(max_workers=6)
        try:
            for group in by_site.values():
                pool.submit(one_site, group)
            for _ in chosen:
                record(*results.get())
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    summaries = [done[source["id"]] for source in chosen]
    if not summaries:
        return {
            "status": "no_sources",
            "sources": [],
            "observations_added": 0,
            "message": "No enabled sources configured for this workspace. Add a property manager URL, run setup for a supported city, or use an agent skill to discover local sources.",
        }
    total_added = sum(int(s.get("observations_added", 0)) for s in summaries)
    failed = sum(s["status"] in ("error", "blocked", "unimplemented") for s in summaries)
    return {
        "status": "partial" if failed and failed < len(summaries) else "error" if failed == len(summaries) else "success",
        "sources": summaries,
        "observations_added": total_added,
        "message": (
            f"Checked {len(summaries)} source(s); {total_added} new or updated observation(s)."
            + (f" {failed} source(s) failed or were blocked." if failed else "")
            + " Previous inventory is retained."
        ),
    }


def _java_working() -> bool:
    from .routing import _java_home
    if _java_home({}):
        return True
    java = shutil.which("java")
    if not java:
        return False
    try:
        proc = subprocess.run([java, "-version"], capture_output=True, text=True, timeout=5, check=False)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def install_skills(target_dir: Path) -> dict:
    """Copy bundled Goldblum agent skills into target_dir/.agents/skills and .claude/skills."""
    target = Path(target_dir).expanduser().resolve()
    skills_root = importlib.resources.files("housing").joinpath("skills")
    installed: list[str] = []
    for entry in sorted(skills_root.iterdir(), key=lambda p: p.name):
        skill_file = entry.joinpath("SKILL.md")
        if not skill_file.is_file():
            continue
        content = skill_file.read_bytes()
        for base in (".agents/skills", ".claude/skills"):
            dest_dir = target / base / entry.name
            dest_dir.mkdir(parents=True, exist_ok=True)
            (dest_dir / "SKILL.md").write_bytes(content)
        installed.append(entry.name)
    return {"target": str(target), "skills": installed, "locations": [".agents/skills", ".claude/skills"]}


def seed_demo(store: Store) -> dict:
    resources = importlib.resources.files("housing").joinpath("examples")
    save_config(store.workspace, json.loads(resources.joinpath("household.json").read_text(encoding="utf-8")))
    summary = store.import_rows(json.loads(resources.joinpath("listings.json").read_text(encoding="utf-8")))
    (store.workspace / "routes.json").write_text(resources.joinpath("routes.json").read_text(encoding="utf-8"), encoding="utf-8")
    pipeline_path = resources.joinpath("pipeline.json")
    if pipeline_path.is_file():
        for entry in json.loads(pipeline_path.read_text(encoding="utf-8")):
            lid = entry.get("id")
            if lid:
                updates = {k: v for k, v in entry.items() if k != "id"}
                store.update_pipeline(lid, **updates)
    for name, ids in json.loads(resources.joinpath("picks.json").read_text(encoding="utf-8")).items():
        save_picks(store, name, [code_of(i) for i in ids])
    return summary


def default_workspace():
    """Prefer Goldblum, while keeping existing searches usable without a move."""
    current = Path(".goldblum")
    legacy = Path(".housing")
    if not (current / "config.json").exists() and (legacy / "config.json").exists():
        return legacy
    return current


def _ago(timestamp: str) -> str:
    try:
        minutes = (datetime.now(timezone.utc) - datetime.fromisoformat(timestamp)).total_seconds() / 60
    except (TypeError, ValueError):
        return "at an unknown time"
    if minutes < 90:
        return f"{max(0, round(minutes))} min ago"
    return f"{round(minutes / 60)} hours ago" if minutes < 2880 else f"{round(minutes / 1440)} days ago"


def doctor(workspace: Path) -> dict:
    """Facts about the install and the saved search. Makes no network request and creates nothing."""
    skills_root = importlib.resources.files("housing").joinpath("skills")
    report = {
        "version": __version__,
        "python": sys.version.split()[0],
        "workspace": str(workspace.resolve()),
        "initialized": (workspace / "config.json").exists(),
        "bundled_skills": sorted(p.name for p in skills_root.iterdir() if p.joinpath("SKILL.md").is_file()) if skills_root.is_dir() else [],
        "routing": {
            "transitous": "ready (zero-key worldwide OSM/GTFS transit, walk, bike, drive)",
            "motis_local": "supported via routing.engine='motis' and routing.motis_url",
            "Rscript": bool(shutil.which("Rscript")),
            "java": _java_working(),
            "note": "R/Java are optional (only for local R5 departure-window percentiles). Transitous needs no setup, but some cities have no bus or train times there.",
        },
        "core": "No Node, Java, R, paid API key, or LLM needed for demo, import, ranking, Transitous commutes, or export.",
        "search": None,
        "problems": [],
        "next": 'goldblum find "Austin, TX"',
    }
    if not report["initialized"]:
        return report
    try:
        value = state(Store(workspace))
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        report["problems"].append(f"The saved search cannot be read: {exc}")
        return report
    config, runs = value["config"], {}
    for run in value["status"]["runs"]:
        runs.setdefault(run["source"], run)
    enabled = [s for s in config.get("sources", []) if s.get("enabled")]
    from .find import home_rows, tally
    report["search"] = {
        "city": config.get("city", ""),
        "ads": len(value["listings"]),
        **tally(home_rows(value)),
        "without_location": sum(row.get("lat") is None for row in value["listings"]),
        "people": [str(p.get("name") or p["id"]) for p in config.get("people", [])],
        "commutes": value["routes"].get("status"),
        "engine": (config.get("routing") or {}).get("engine", "transitous"),
        "sources": [{"id": s["id"], "name": s.get("name") or s["id"], "last_status": runs.get(s["id"], {}).get("status"),
                     "last_run": runs.get(s["id"], {}).get("captured_at"), "homes": runs.get(s["id"], {}).get("count")} for s in enabled],
    }
    for source in enabled:
        run = runs.get(source["id"])
        if run and run["status"] in ("error", "blocked", "unimplemented"):
            report["problems"].append(f"{source.get('name') or source['id']} failed {_ago(run['captured_at'])}: {run['message']}")
    if not enabled:
        report["problems"].append("No sources are switched on. Add one in the app under Brief & sources.")
    if value["routes"].get("status") == "stale":
        report["problems"].append("Saved commutes no longer match the workplaces or apartments. Run goldblum find to time them again.")
    if not config.get("people"):
        report["problems"].append('Nobody has a workplace yet: goldblum find --work "Alex: 500 W 2nd St, 35 min, transit"')
    if not value["listings"]:
        report["next"] = "goldblum find" if config.get("city") else report["next"]
    else:
        report["next"] = "goldblum"
    return report


def doctor_text(report: dict) -> str:
    lines = [f"Goldblum {report['version']} is installed and working (Python {report['python']}). It needs no keys or accounts."]
    search = report["search"]
    if search:
        lines.append(f"Your search: {search['city'] or 'no city yet'}, {search['homes']} apartments saved, {search['passing']} fit every limit"
                     + (f" and {search['to_check']} more might, if you check what the listing leaves out." if search["to_check"] else "."))
        lines.append(f"Kept in {report['workspace']}, on this computer only.")
        lines.append("Commutes for: " + (", ".join(search["people"]) or "nobody yet") + {
            "success": ", up to date.", "partial": ", timed with some gaps.", "stale": ", out of date.", "not_run": ", not timed yet.",
        }.get(search["commutes"], "."))
        for source in search["sources"]:
            seen = f"{source['last_status']}, {source['homes']} apartments {_ago(source['last_run'])}" if source["last_run"] else "not checked yet"
            lines.append(f"Source: {source['name']} ({seen})")
    elif not report["initialized"]:
        lines.append(f"No search in this folder yet ({report['workspace']}).")
    if report["problems"]:
        lines += ["", "Worth fixing:"] + [f"  - {problem}" for problem in report["problems"]]
    return "\n".join([*lines, "", f"Next: {report['next']}"])


def find_command(args) -> int:
    from .find import ask_missing, run_find, saved_search, table, terminal_progress
    if args.json and args.quiet:
        progress = {}
    else:  # With --json, stdout carries only the result.
        progress = {"progress": terminal_progress(sys.stderr if args.json else sys.stdout)}
    ask = {key: getattr(args, key) for key in ("city", "beds", "baths", "sqft", "budget", "max_rent", "people", "move_in", "pets", "parking",
                                               "income_restricted", "timezone", "currency", "work")}
    workspace = args.workspace.expanduser().resolve()
    saved = saved_search(Store(workspace)) if (workspace / "config.json").exists() else None
    if not saved and sys.stdin.isatty() and not args.json:
        ask = ask_missing(ask, saved)
    elif not saved and not ask["city"]:
        raise ValueError('Name a city, for example: goldblum find "Austin, TX" --beds 2 --budget 1100 --work "Alex: 500 W 2nd St, 35 min, transit"')
    from .find import parse_work
    for line in ask.get("work") or []:
        parse_work(line)  # Catch a typing mistake before anything is saved or fetched.
    store = Store(workspace)
    result = run_find(store, ask, **progress, prepare=args.prepare)
    if args.prepare:
        print_json(result)
        return 0
    if args.json:
        print_json(result)
        return 0 if result["counts"]["homes"] else 1
    print("\n" + table(result) + "\n")
    flag = "" if args.workspace == default_workspace() else f" --workspace {args.workspace}"
    again = "goldblum" if args.workspace == default_workspace() else f"goldblum --workspace {args.workspace}"
    print(f"Saved in {store.workspace}\n  Open it:          {again}\n  Refresh it:       {again} find\n"
          f"  Hear about news:  {again} watch --notify https://ntfy.sh/your-secret-topic\n")
    if args.no_open:
        return 0 if result["counts"]["homes"] else 1
    from .server import serve
    serve(store, args.port, open_browser=True)
    return 0


def _city_store(args) -> Store:
    """The workspace for reading a whole city. A new one is set to that city with every filter open, so the app shows it all."""
    store = Store(args.workspace.expanduser().resolve())
    fresh = not (store.workspace / "config.json").exists()
    city = "" if fresh else load_config(store.workspace).get("city") or ""
    if city and city.strip().lower() != args.city.strip().lower():
        raise ValueError(f'This search is for {city}. Keep the two apart: goldblum --workspace another-folder {args.command} "{args.city}"')
    if fresh:
        save_config(store.workspace, default_config(args.city))
    if not city:
        setup(store, args.city, {})
    return store


def city_command(args) -> int:
    from .wholecity import city_limits, collect_city, snapshot
    store = _city_store(args)
    progress = collect_city(store, args.city)
    homes, summary = snapshot(store.listings(ad_pages=False), args.city, city_limits(args.city, store.workspace))
    summary["sites"] = {key: {k: v for k, v in entry.items() if k != "left"} | {"unread_pages": len(entry.get("left") or [])} for key, entry in progress.items()}
    folder = args.out or store.workspace / "snapshot"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "listings.json").write_text(json.dumps(homes), encoding="utf-8")
    (folder / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"{summary['unique']:,} different listings in {args.city}, from {summary['raw_rows']:,} ads. The facts are in {folder}\n"
          "Run goldblum to open and filter them.")
    return 0 if homes else 1


def window_command(args) -> int:
    from . import chrome
    store = _city_store(args)
    path = store.workspace / "window.json"
    progress = {}
    if args.resume and path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if previous.get("city") != args.city or previous.get("version") != 1:
            raise SystemExit("This workspace has no compatible window checkpoint for that city.")
        progress = previous["sites"]

    def checkpoint(sites):
        _write_private(path, {"version": 1, "city": args.city, "read_at": datetime.now(timezone.utc).isoformat(), "sites": sites})

    folder = store.workspace / "window-pages"
    if not args.resume and path.exists():
        raise SystemExit("This workspace already has window results. Use --resume or choose a different workspace.")
    if args.pages < 1:
        raise SystemExit("--pages must be at least 1.")
    print("Opening a separate Chrome window with none of your accounts in it. If a site asks whether you are human, answer it there.\n"
          "Closing the window stops the search.", flush=True)
    window = chrome.Window(store.workspace / "chrome", reuse=args.resume)
    saved = []
    try:
        report = chrome.read_city(window, args.city, args.sites or list(chrome.SITES), args.pages, folder,
                                 lambda rows: saved.append(store.import_rows(rows)["received"]), lambda text: print(text, flush=True),
                                 progress=progress, checkpoint=checkpoint)
    finally:
        if not window.keep_open:
            window.close()
    checkpoint(report)
    print(f"{sum(saved):,} listings saved in {store.workspace}")
    return 0 if saved or any(entry["homes"] for entry in report.values()) else 1


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # Older Windows consoles cannot show every letter in an address.
            stream.reconfigure(errors="replace")
    if hasattr(sys.stdin, "reconfigure"):  # Roommates' picks arrive as UTF-8, whatever the console uses.
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="Goldblum: find apartments in your city and compare multi-roommate commutes. Run it alone to open your search.",
        epilog='Start here: goldblum find "Austin, TX" --beds 3 --budget 1100 --work "Alex: 500 W 2nd St, 35 min, transit"',
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--workspace", type=Path, default=default_workspace(), help="private data directory (default .goldblum; existing .housing reused)")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("find", help="one command: collect apartments, time everyone's commute, rank them and open the shortlist",
                       description="Collect apartments, time everyone's commute, rank them and open the shortlist. "
                                   "Run it again without options to refresh the saved search.")
    p.add_argument("city", nargs="?", help='for example "Austin, TX" or "Leeds, UK"')
    p.add_argument("--beds", "--bedrooms", help="fewest bedrooms")
    p.add_argument("--baths", "--bathrooms", help="fewest bathrooms")
    p.add_argument("--budget", help="most each person can pay a month")
    p.add_argument("--max-rent", help="most the whole apartment can cost a month")
    p.add_argument("--people", "--residents", type=int, help="how many people split the rent (default: one per bedroom)")
    p.add_argument("--work", action="append", metavar='"NAME: PLACE, 35 min, transit"',
                   help="where someone needs to get to; repeat for each person. PLACE is an address, a name or lat,lon")
    p.add_argument("--sqft", help="smallest floor area")
    p.add_argument("--move-in", metavar="YYYY-MM-DD")
    p.add_argument("--pets", action=argparse.BooleanOptionalAction, default=None, help="must allow pets")
    p.add_argument("--parking", action=argparse.BooleanOptionalAction, default=None, help="must have parking")
    p.add_argument("--income-restricted", choices=("include", "flag", "exclude"),
                   help="homes only for renters under an income limit, and waiting lists: rank them with the rest, "
                        "after the rest with a warning (the default), or leave them out")
    p.add_argument("--timezone")
    p.add_argument("--currency")
    p.add_argument("--prepare", action="store_true", help="save the search and match the workplaces, but read no rental site; the app then opens on its filled-in form")
    p.add_argument("--no-open", action="store_true", help="print the shortlist and stop instead of opening the app")
    p.add_argument("--json", action="store_true", help="print the result as JSON and stop; progress goes to stderr")
    p.add_argument("--quiet", action="store_true", help="with --json, no progress lines")
    p.add_argument("--port", type=int, default=8765)
    p = sub.add_parser("city", help="read every listing in a whole city, all sizes and rents, and save the facts to filter later",
                       description="Read every listing in a city with no size or rent limit. It saves as it goes: run it again within a day to carry on.")
    p.add_argument("city", help='for example "Chicago, IL"')
    p.add_argument("--out", type=Path, help="folder for listings.json and summary.json (default: snapshot in the workspace)")
    p = sub.add_parser("window", help="read sites that only answer a real browser, in a separate Chrome window you can see",
                       description="Open the first result pages of Zillow, Apartments.com and others in a separate Chrome window, at a person's pace.")
    p.add_argument("city", help='for example "Chicago, IL"')
    p.add_argument("--pages", type=int, default=3, help="result pages to read on each site (default 3)")
    p.add_argument("--resume", action="store_true", help="carry on from the last saved page in this workspace")
    p.add_argument("--sites", nargs="+", choices=("redfin", "apartments", "rentcafe", "zillow", "zumper", "realtor"), help="only these sites")
    p = sub.add_parser("watch", help="keep checking the saved search and message you about new apartments and price drops",
                       description="Keep checking the saved search. The first check is silent; after that you hear only about new homes "
                                   "that pass every limit and price drops on homes that pass.")
    p.add_argument("--every", default="30m", help="how often to check: 30m, 2h, 1d (default 30m, at least 10m)")
    p.add_argument("--notify", default=os.environ.get("GOLDBLUM_NOTIFY"), metavar="URL",
                   help="ntfy topic, Discord or Slack webhook, Telegram sendMessage link, or any address that accepts JSON (or set GOLDBLUM_NOTIFY)")
    p.add_argument("--once", action="store_true", help="check once and stop, for cron")
    p.add_argument("--test", action="store_true", help="send a test message and stop")
    p = sub.add_parser("init", help="create an empty private workspace")
    p.add_argument("--city", default="")
    p = sub.add_parser("demo", help="initialize synthetic multi-roommate demo (use --serve to open immediately)")
    p.add_argument("--serve", action="store_true", help="start the local UI immediately after seeding")
    p.add_argument("--port", type=int, default=8765)
    p = sub.add_parser("start", help="open your search; create a private workspace if needed")
    p.add_argument("--city", default=None)
    p.add_argument("--port", type=int, default=8765)
    p = sub.add_parser("setup", help="save search requirements, timezone/currency, and starter sources for a city")
    p.add_argument("--city", required=False, default="Chicago")
    p.add_argument("--timezone", default=None)
    p.add_argument("--currency", default=None)
    p.add_argument("--residents", type=int, default=1)
    p.add_argument("--budget-per-person", type=float)
    p.add_argument("--max-rent", type=float)
    p.add_argument("--bedrooms", type=float)
    p.add_argument("--bathrooms", type=float)
    p.add_argument("--sqft", type=float)
    p.add_argument("--move-in")
    p = sub.add_parser("doctor", help="say in plain words whether everything works and what to do next")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("skills", help="install bundled agent skills for Claude Code, Codex, and other agents")
    p.add_argument("action", nargs="?", choices=["install"], default="install")
    p.add_argument("--target", type=Path, default=Path("."))
    p = sub.add_parser("network", help="preview or download public Chicago routing inputs for optional local R5")
    p.add_argument("--city")
    p.add_argument("--download", action="store_true")
    p.add_argument("--refresh", action="store_true", help="replace existing inputs and rebuild the derived graph next run")
    p = sub.add_parser("import", help="import JSON or CSV listings")
    p.add_argument("path", type=Path)
    p = sub.add_parser("geocode", help="find one place the way a search does, or ask one address service with --provider")
    p.add_argument("address", help="Street address or place name")
    p.add_argument("--provider", choices=("auto", "census", "nominatim"), default="auto")
    p = sub.add_parser("geocode-listings", help="look up missing listing coordinates worldwide")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--provider", choices=("auto", "census", "nominatim"), default="auto")
    for name in ("collect", "refresh"):
        p = sub.add_parser(name, help="bounded collection from enabled sources")
        p.add_argument("--source")
    p = sub.add_parser("sources", help="list this search's sources, or test a city's list of property managers")
    p.add_argument("action", nargs="?", choices=["check", "catalog", "test"], default="check")
    p.add_argument("files", nargs="*", type=Path, help="with test: the lists to check, or all of them")
    p = sub.add_parser("assisted", help="plan browser work, extract batches, and import captures")
    assisted = p.add_subparsers(dest="assisted_command", required=True)
    assisted.add_parser("plan", help="show coverage gaps and saved resume points")
    capture = assisted.add_parser("import", help="import a browser capture and save its progress")
    capture.add_argument("path", type=Path)
    script = assisted.add_parser("script", help="print the read-only DOM batch extractor")
    from .browser import RECIPES
    script.add_argument("--recipe", choices=RECIPES, default="generic")
    script.add_argument("--source", required=True)
    script.add_argument("--search-url", help="original filtered search URL, preserved across pages")
    script.add_argument("--options", type=Path, help="JSON with actual applied criteria, limits, or generic selectors")
    p = sub.add_parser("status", help="compact machine-readable state and review queue")
    p.add_argument("--json", action="store_true", help="JSON is the default")
    sub.add_parser("route", help="compute configured outbound/return commutes (Transitous/MOTIS any-city or local R5)")
    sub.add_parser("compare", help="print complete and incomplete household commute rankings")
    p = sub.add_parser("rank", help="print reasoned multi-factor rankings from the household brief")
    p.add_argument("--preset", choices=tuple(WEIGHT_PRESETS.keys()), default=None)
    p = sub.add_parser("pipeline", help="update a listing's pipeline stage, tier, tour time, or next action")
    p.add_argument("listing_id")
    p.add_argument("--stage", choices=PIPELINE_STAGES)
    p.add_argument("--tier", choices=PIPELINE_TIERS)
    p.add_argument("--tour-time")
    p.add_argument("--follow-up-due")
    p.add_argument("--next-action")
    p.add_argument("--contact-name")
    p.add_argument("--contact-channel")
    p.add_argument("--note")
    p = sub.add_parser("recheck", help="bounded live-URL recheck for active and shortlisted listings")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--id", action="append", dest="listing_ids")
    p = sub.add_parser("share", help="make one web page of apartments for roommates, without workplaces, names or notes")
    p.add_argument("--output", type=Path, default=Path("shortlist.html"))
    p.add_argument("--include-names", "--include-destinations", action="store_true", help="show first names beside the commutes instead of Person 1")
    p.add_argument("--include-notes", action="store_true", help="show your private notes")
    p = sub.add_parser("picks", help="save which apartments a roommate likes, from the message or codes the shared page gave them")
    p.add_argument("message", nargs="?", help='the copied message, or "-" to read it from stdin; leave out to list everyone\'s picks')
    p.add_argument("--name", help="whose picks, when giving codes instead of a message")
    p.add_argument("--codes", help='codes separated by commas; "" clears that person\'s picks')
    p = sub.add_parser("export", help="export listing facts without household destinations")
    p.add_argument("--format", choices=("json", "csv"), default="csv")
    p.add_argument("--output", type=Path)
    p = sub.add_parser("review", help="serve the bundled interface on 127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    try:
        if args.command is None:
            if not sys.stdout.isatty():  # An agent or a script wants the help, not a server that never returns.
                parser.print_help()
                return 0
            store = Store(args.workspace)
            if not (store.workspace / "config.json").exists():
                save_config(store.workspace, default_config())
            load_config(store.workspace)
            from .server import serve
            serve(store, 8765, open_browser=True)
            return 0
        if args.command == "find":
            return find_command(args)
        if args.command == "city":
            return city_command(args)
        if args.command == "window":
            return window_command(args)
        if args.command == "watch":
            from .watch import test_message, watch
            workspace = args.workspace.expanduser().resolve()
            if not (workspace / "config.json").exists():
                raise ValueError('There is no saved search here yet. Start with: goldblum find "Austin, TX"')
            if args.test:
                if not args.notify:
                    raise ValueError("Add --notify with the address to test")
                test_message(Store(workspace), args.notify)
                print("Sent. If nothing arrives, check the address.")
                return 0
            return watch(Store(workspace), args.every, args.notify, args.once, lambda line: print(line, flush=True))
        if args.command == "doctor":
            report = doctor(args.workspace.expanduser())
            if args.json:
                print_json(report)
            else:
                print(doctor_text(report))
            return 0
        if args.command == "sources" and args.action == "test":
            from .managers import check_lists
            return 0 if check_lists(args.files, lambda line: print(line, flush=True)) else 1
        if args.command == "skills":
            print_json(install_skills(args.target))
            return 0
        workspace = args.workspace.expanduser().resolve()
        if args.command not in ("init", "demo", "start", "setup"):
            load_config(workspace)
        store = Store(workspace)
        if args.command in ("start", "setup"):
            if not (store.workspace / "config.json").exists():
                save_config(store.workspace, default_config(args.city or ""))
            if args.command == "setup":
                search = {
                    "residents": args.residents,
                    "budget_per_person": args.budget_per_person,
                    "max_rent": args.max_rent,
                    "min_bedrooms": args.bedrooms if args.bedrooms is not None else args.residents,
                    "min_bathrooms": args.bathrooms,
                    "min_sqft": args.sqft,
                    "move_in_date": args.move_in,
                }
                print_json(setup(store, args.city, search, timezone=args.timezone, currency=args.currency))
            else:
                if args.city:
                    setup(store, args.city, load_config(store.workspace).get("search", {}))
                from .server import serve
                serve(store, args.port)
        elif args.command in ("init", "demo"):
            already = (store.workspace / "config.json").exists()
            if already and not (args.command == "demo" and getattr(args, "serve", False)):
                raise ValueError("Workspace already initialized; choose --workspace NEW_DIRECTORY to preserve existing data")
            if args.command == "demo":
                summary = seed_demo(store) if not already else {"listings": len(store.listings()), "reused": True}
                if getattr(args, "serve", False):
                    from .server import serve
                    serve(store, args.port)
                    return 0
            else:
                save_config(store.workspace, default_config(getattr(args, "city", "")))
                summary = {"listings": 0}
            print_json({"workspace": str(store.workspace), **summary, "next": "goldblum review (with the same --workspace, if customized)"})
        elif args.command == "import":
            load_config(store.workspace)
            print_json(store.import_rows(read_listings(args.path)))
        elif args.command == "geocode":
            from .find import look_up
            from .geocode import geocode_any
            cfg = load_config(store.workspace)
            print_json(look_up(args.address, store, cfg) if args.provider == "auto" else geocode_any(args.address, store.workspace / "geocodes", city=cfg.get("city", ""), currency=cfg.get("currency", "USD"), provider=args.provider))
        elif args.command == "geocode-listings":
            print_json(geocode_listings(store, args.limit, provider=args.provider))
        elif args.command == "network":
            from .network import prepare
            print_json(prepare(store.workspace, load_config(store.workspace), download=args.download,
                               refresh=args.refresh, city=args.city))
        elif args.command in ("collect", "refresh"):
            result = collect(store, args.source)
            print_json(result)
            if result.get("status") == "no_sources":
                return 0
            return 1 if any(s["status"] in ("error", "blocked", "unimplemented") for s in result["sources"]) else 0
        elif args.command == "assisted":
            from .assisted import plan, ingest
            if args.assisted_command == "plan":
                print_json(plan(store))
            elif args.assisted_command == "import":
                print_json(ingest(store, args.path))
            else:
                from .browser import extraction_script
                from .sources import source_catalog
                config = load_config(store.workspace)
                city = config.get("city", "")
                sources = {s["id"]: s for s in (source_catalog(city) if city else [])}
                for source in config.get("sources", []):
                    sources[source["id"]] = {**sources.get(source["id"], {}), **source}
                options = dict(sources.get(args.source, {}).get("browser_options", {}))
                if args.options:
                    supplied = json.loads(args.options.read_text(encoding="utf-8"))
                    if not isinstance(supplied, dict):
                        raise ValueError("Browser options must be a JSON object")
                    options.update(supplied)
                print(extraction_script(args.source, args.recipe, args.search_url, options))
        elif args.command == "sources":
            config = load_config(store.workspace)
            from .sources import source_catalog
            city = config.get("city", "")
            print_json({"sources": (source_catalog(city) if city else []) if args.action == "catalog" else config.get("sources", []), "network_requests": 0, "note": "Configuration only. Run collect for fresh listings."})
        elif args.command == "status":
            load_config(store.workspace)
            print_json(store.status())
        elif args.command == "route":
            result = route(store)
            print_json({k: v for k, v in result.items() if k != "results"} | {"route_rows": len(result.get("results", []))})
        elif args.command == "compare":
            value = state(store)
            print_json({"route_status": value["routes"].get("status"), "rankings": value["rankings"]})
        elif args.command == "rank":
            value = state(store)
            scored = score_all(value["listings"], value["config"], value["rankings"], weights=args.preset) if args.preset else value["scored"]
            print_json({"preset": args.preset or "custom", "sieve": value["search_summary"].get("sieve"), "ranked": scored})
        elif args.command == "pipeline":
            updates = {}
            for arg_name, field_name in (
                ("stage", "stage"), ("tier", "tier"), ("tour_time", "tour_time"),
                ("follow_up_due", "follow_up_due"), ("next_action", "next_action"),
                ("contact_name", "contact_name"), ("contact_channel", "contact_channel"),
                ("note", "note"),
            ):
                val = getattr(args, arg_name, None)
                if val is not None:
                    updates[field_name] = val
            print_json(store.update_pipeline(args.listing_id, **updates))
        elif args.command == "recheck":
            print_json(recheck_listings(store, listing_ids=args.listing_ids, limit=args.limit))
        elif args.command == "share":
            value = state(store)
            html = render_share_html(
                value["listings"],
                value["config"],
                value["rankings"],
                include_notes=args.include_notes,
                include_names=args.include_names,
                picks=value["picks"],
            )
            args.output.write_text(html, encoding="utf-8")
            print_json({"output": str(args.output.resolve()), "listings": len(value["listings"]), "names_shown": args.include_names, "notes_shown": args.include_notes, "workplaces_shown": False})
        elif args.command == "picks":
            print_json(picks_command(store, args))
        elif args.command == "export":
            load_config(store.workspace)
            data = export_csv(store.listings()) if args.format == "csv" else json.dumps({"listings": store.listings()}, indent=2) + "\n"
            if args.output:
                args.output.write_text(data, encoding="utf-8")
                print_json({"output": str(args.output.resolve()), "listings": len(store.listings())})
            else:
                print(data, end="")
        elif args.command == "review":
            load_config(store.workspace)
            from .server import serve
            serve(store, args.port)
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        if args.command in (None, "find", "watch") and not getattr(args, "json", False):
            print(f"goldblum: {exc}", file=sys.stderr)
        else:
            print_json({"error": str(exc)}, file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Everything found so far is saved.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
