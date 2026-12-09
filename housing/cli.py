"""The same bounded commands serve humans and coding agents."""
from __future__ import annotations

import argparse
import importlib.resources
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .cities_meta import resolve_city_meta
from .config import default_config, load_config, save_config
from .ranking import WEIGHT_PRESETS, score_all
from .recheck import recheck_listings
from .search import assess, effective_monthly_cost, summarize, validate_search
from .share import render_share_html
from .store import PIPELINE_STAGES, PIPELINE_TIERS, Store, duplicate_groups, export_csv, read_listings


def print_json(value, *, file=None):
    print(json.dumps(value, indent=2, allow_nan=False), file=file or sys.stdout)


def state(store):
    config = load_config(store.workspace)
    listings = store.review_listings()
    path = store.workspace / "routes.json"
    routes = json.loads(path.read_text()) if path.exists() else {"results": [], "status": "not_run"}
    rankings = []
    if routes.get("results"):
        from .routing import rank_listings, routes_match
        if routes_match(listings, config, routes):
            rankings = rank_listings(listings, config.get("people", []), routes)
        else:
            routes = {"results": [], "status": "stale", "message": "Origins or routing configuration changed. Run goldblum route again."}
    rank_by_id = {str(r["listing_id"]): r for r in rankings if isinstance(r, dict)}
    for listing in listings:
        listing["search"] = assess(listing, config.get("search", {}), rank_by_id.get(str(listing["id"])))
        listing["effective_monthly_cost"] = effective_monthly_cost(listing)
    scored = score_all(listings, config, rankings)
    from .sources import source_catalog
    from .assisted import plan
    city = config.get("city", "")
    return {
        "listings": listings,
        "config": config,
        "routes": routes,
        "rankings": rankings,
        "scored": scored,
        "weight_presets": WEIGHT_PRESETS,
        "pipeline_stages": list(PIPELINE_STAGES),
        "events": store.events(limit=40),
        "status": store.status(),
        "search_summary": summarize(listings, config.get("search", {}), rankings),
        "duplicate_groups": duplicate_groups(listings),
        "source_catalog": source_catalog(city) if city else [],
        "collection_plan": plan(store),
    }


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
    config["search"] = validate_search(dict(search or {}))
    config.setdefault("routing", {"engine": "transitous"})
    if include_sources and clean_city:
        defaults = default_sources(clean_city, config["search"])
        generated = {s["id"] for s in defaults}
        custom = [s for s in config.get("sources", []) if s["id"] not in generated and not s.get("catalog_source")]
        config["sources"] = defaults + custom
    save_config(store.workspace, config)
    return {"saved": True, "city_meta": meta, "config": config}


def geocode_listings(store, limit=25, provider="auto"):
    from .geocode import geocode_any
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("Geocode limit must be between 1 and 100")
    config = load_config(store.workspace)
    city = config.get("city", "")
    currency = config.get("currency", "USD")
    updated, unresolved, lookups = [], [], {}
    providers_used = set()
    for row in store.listings():
        if row.get("lat") is not None or not row.get("address"):
            continue
        address = row["address"]
        if city and city.split(",")[0].strip().lower() not in address.lower():
            address += ", " + city
        if address not in lookups:
            if len(lookups) >= limit:
                break
            try:
                res = geocode_any(address, store.workspace / "geocodes", city=city, currency=currency, provider=provider)
                lookups[address] = res.get("matches", [])
                if res.get("provider"):
                    providers_used.add(res["provider"])
            except (ValueError, RuntimeError, OSError) as exc:
                lookups[address] = []
                unresolved.append({"id": row["id"], "reason": str(exc)})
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
        "unresolved": unresolved,
        "note": "Estimated address locations; review map before routing.",
    }


def route(store):
    from .routing import compute_routes
    payload = compute_routes(store.listings(), load_config(store.workspace), store.workspace / "routing")
    path = store.workspace / "routes.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    if os.name == "posix":
        temp.chmod(0o600)
    temp.replace(path)
    return payload


def collect(store, only=None):
    from .collectors import collect_source
    config = load_config(store.workspace)
    sources = config.get("sources", [])
    if only and not any(s["id"] == only for s in sources):
        raise ValueError(f"Unknown source: {only}")
    summaries = []
    for source in sources:
        if (only and source["id"] != only) or not source.get("enabled", False):
            continue
        source = {**source, "search": {**source.get("search", {}), **config.get("search", {})}}
        result = collect_source(source)
        rows = result.get("listings", [])
        # Import transaction validates all rows before writing any observation.
        try:
            imported = store.import_rows(rows) if rows else {"observations_added": 0}
        except ValueError as exc:
            result = {"status": "error", "message": f"Invalid adapter output: {exc}", "requests": result.get("requests", 0), "listings": []}
            imported = {"observations_added": 0}
        store.record_run(source["id"], result)
        summaries.append({"source": source["id"], **{k: v for k, v in result.items() if k != "listings"}, **imported})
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
    save_config(store.workspace, json.loads(resources.joinpath("household.json").read_text()))
    summary = store.import_rows(json.loads(resources.joinpath("listings.json").read_text()))
    (store.workspace / "routes.json").write_text(resources.joinpath("routes.json").read_text())
    pipeline_path = resources.joinpath("pipeline.json")
    if pipeline_path.is_file():
        for entry in json.loads(pipeline_path.read_text()):
            lid = entry.get("id")
            if lid:
                updates = {k: v for k, v in entry.items() if k != "id"}
                store.update_pipeline(lid, **updates)
    return summary


def default_workspace():
    """Prefer Goldblum, while keeping existing searches usable without a move."""
    current = Path(".goldblum")
    legacy = Path(".housing")
    if not (current / "config.json").exists() and (legacy / "config.json").exists():
        return legacy
    return current


def main(argv=None):
    parser = argparse.ArgumentParser(description="Goldblum: find apartments in any city and compare multi-roommate commutes")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--workspace", type=Path, default=default_workspace(), help="private data directory (default .goldblum; existing .housing reused)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("init", help="create an empty private workspace")
    p.add_argument("--city", default="")
    p = sub.add_parser("demo", help="initialize synthetic multi-roommate demo (use --serve to open immediately)")
    p.add_argument("--serve", action="store_true", help="start the local UI immediately after seeding")
    p.add_argument("--port", type=int, default=8765)
    p = sub.add_parser("start", help="open your search; create a private workspace if needed")
    p.add_argument("--city", default=None)
    p.add_argument("--port", type=int, default=8765)
    p = sub.add_parser("setup", help="save search requirements, timezone/currency, and starter sources for any city")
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
    sub.add_parser("doctor", help="inspect installation, bundled skills, and routing options")
    p = sub.add_parser("skills", help="install bundled agent skills for Claude Code, Codex, and other agents")
    p.add_argument("action", nargs="?", choices=["install"], default="install")
    p.add_argument("--target", type=Path, default=Path("."))
    p = sub.add_parser("network", help="preview or download public Chicago routing inputs for optional local R5")
    p.add_argument("--city")
    p.add_argument("--download", action="store_true")
    p.add_argument("--refresh", action="store_true", help="replace existing inputs and rebuild the derived graph next run")
    p = sub.add_parser("import", help="import JSON or CSV listings")
    p.add_argument("path", type=Path)
    p = sub.add_parser("geocode", help="explicitly geocode one address (US Census + OpenStreetMap Nominatim)")
    p.add_argument("address", help="Street address to geocode")
    p.add_argument("--provider", choices=("auto", "census", "nominatim"), default="auto")
    p = sub.add_parser("geocode-listings", help="look up missing listing coordinates worldwide")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--provider", choices=("auto", "census", "nominatim"), default="auto")
    for name in ("collect", "refresh"):
        p = sub.add_parser(name, help="bounded collection from enabled sources")
        p.add_argument("--source")
    p = sub.add_parser("sources", help="inspect configured sources without fetching")
    p.add_argument("action", nargs="?", choices=["check", "catalog"], default="check")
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
    p = sub.add_parser("share", help="export a privacy-safe single-file HTML shortlist for roommates")
    p.add_argument("--output", type=Path, default=Path("shortlist.html"))
    p.add_argument("--include-notes", action="store_true")
    p.add_argument("--include-destinations", action="store_true")
    p = sub.add_parser("export", help="export listing facts without household destinations")
    p.add_argument("--format", choices=("json", "csv"), default="csv")
    p.add_argument("--output", type=Path)
    p = sub.add_parser("review", help="serve the bundled interface on 127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            skills_root = importlib.resources.files("housing").joinpath("skills")
            bundled_skills = sorted(p.name for p in skills_root.iterdir() if p.joinpath("SKILL.md").is_file()) if skills_root.is_dir() else []
            print_json({
                "version": __version__,
                "python": sys.version.split()[0],
                "workspace": str(args.workspace.resolve()),
                "initialized": (args.workspace / "config.json").exists(),
                "bundled_skills": bundled_skills,
                "routing": {
                    "transitous": "ready (zero-key worldwide OSM/GTFS transit, walk, bike, drive)",
                    "motis_local": "supported via routing.engine='motis' and routing.motis_url",
                    "Rscript": bool(shutil.which("Rscript")),
                    "java": _java_working(),
                    "note": "R/Java are optional (only for local R5 departure-window percentiles). Transitous works in any city out of the box.",
                },
                "core": "No Node, Java, R, paid API key, or LLM needed for demo, import, ranking, Transitous commutes, or export.",
            })
            return 0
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
            from .geocode import geocode_any
            cfg = load_config(store.workspace)
            print_json(geocode_any(args.address, store.workspace / "geocodes", city=cfg.get("city", ""), currency=cfg.get("currency", "USD"), provider=args.provider))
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
                    supplied = json.loads(args.options.read_text())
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
                include_destinations=args.include_destinations,
            )
            args.output.write_text(html, encoding="utf-8")
            print_json({"output": str(args.output.resolve()), "listings": len(value["listings"]), "private_destinations_omitted": not args.include_destinations})
        elif args.command == "export":
            load_config(store.workspace)
            data = export_csv(store.listings()) if args.format == "csv" else json.dumps({"listings": store.listings()}, indent=2) + "\n"
            if args.output:
                args.output.write_text(data)
                print_json({"output": str(args.output.resolve()), "listings": len(store.listings())})
            else:
                print(data, end="")
        elif args.command == "review":
            load_config(store.workspace)
            from .server import serve
            serve(store, args.port)
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print_json({"error": str(exc)}, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
