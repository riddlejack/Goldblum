"""Portable, local routing and commute ranking.

The Python layer validates configuration, limits work to requested scenarios,
and ranks only complete same-mode round trips.  Times come from Transitous or
another MOTIS server in batches (``matrix.py``), or from R5 through the bundled
``r5r_runner.R`` subprocess.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib import parse as urlparse_mod
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import matrix
from .matrix import TRANSITOUS_URL


SCHEMA_VERSION = 2
ENGINE_ADAPTER_REVISION = 3
SUPPORTED_ENGINES = ("transitous", "motis", "r5r")
SUPPORTED_MODES = ("walk", "transit", "bike", "drive")
DEFAULT_ROUTING: dict[str, Any] = {
    "engine": "transitous",
    "motis_url": TRANSITOUS_URL,
    "round_coords": 4,
    "date": None,
    "outbound_time": "08:00",
    "return_time": "17:30",
    "time_window_minutes": 10,
    "percentile": 50,
    "threads": 2,
    "max_memory_gb": 8,
    "max_trip_minutes": 120,
    "max_walk_minutes": 30,
    "walk_speed_kmh": 4.8,
    "bike_speed_kmh": 16.0,
    "max_lts": 2,
    "drive_enabled": False,
    "drive_parking_minutes": 0.0,
    "listing_ids": None,
    "max_origins": 20000,
    "cache": True,
    "timeout_seconds": 900,
    # Be there by this time, instead of leaving home at outbound_time.
    "arrive_by": None,
    # Transit is timed this many times, this many minutes apart.
    "time_samples": 5,
    "time_sample_minutes": 5,
}
# Left out of fingerprints at their defaults, so older saved routes still match.
_LATER_SETTINGS = ("arrive_by", "time_samples", "time_sample_minutes")


class RoutingError(RuntimeError):
    """Raised when a real route computation cannot be completed safely."""


NO_TIMETABLE = "No public transport was found for any home. The timetable may not cover this place or date."


def _json_hash(value: Any) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _next_tuesday(tz_name: str) -> str:
    try:
        today = datetime.now(ZoneInfo(tz_name)).date()
    except ZoneInfoNotFoundError:
        today = date.today()
    day = today + timedelta(days=(1 - today.weekday()) % 7 or 7)
    # Holiday timetables would make every commute look worse than it is.
    while (day.month, day.day) >= (12, 22) or (day.month, day.day) <= (1, 3):
        day += timedelta(days=7)
    return day.isoformat()


def _routing_settings(config: dict[str, Any]) -> dict[str, Any]:
    routing = dict(DEFAULT_ROUTING)
    raw = config.get("routing") or {}
    if not isinstance(raw, dict):
        raise RoutingError("config.routing must be an object")
    routing.update(raw)
    if "engine" not in raw and routing.get("network_dir"):
        routing["engine"] = "r5r"
    if not routing.get("date") and routing.get("engine") in ("transitous", "motis"):
        routing["date"] = _next_tuesday(str(config.get("timezone") or "UTC"))
    return routing


def _canonical_config(config: dict[str, Any]) -> dict[str, Any]:
    """Return only configuration that can change routing or result mapping."""

    routing = _routing_settings(config)
    if not (config.get("routing") or {}).get("date"):
        routing["date"] = None  # "The coming Tuesday" must not expire weekly.
    for key in _LATER_SETTINGS:
        if routing[key] == DEFAULT_ROUTING[key]:
            routing.pop(key)
    if routing["max_origins"] == DEFAULT_ROUTING["max_origins"]:
        routing["max_origins"] = 1000  # The default until 0.9, so commutes saved before still match.
    # Cache behavior, process timeout, and executable locations do not change
    # route values.  Local paths are represented in the separate network stamp.
    for key in ("cache", "timeout_seconds", "rscript", "java_home"):
        routing.pop(key, None)
    people: list[dict[str, Any]] = []
    for person in config.get("people") or []:
        people.append(
            {
                "id": person.get("id"),
                "modes": person.get("modes") or [],
                "destinations": [
                    {
                        "id": destination.get("id"),
                        "lat": destination.get("lat"),
                        "lon": destination.get("lon"),
                        "date": destination.get("date"),
                        "outbound_time": destination.get("outbound_time"),
                        "return_time": destination.get("return_time"),
                        **({"arrive_by": destination["arrive_by"]} if destination.get("arrive_by") else {}),
                    }
                    for destination in (person.get("destinations") or [])
                ],
            }
        )
    return {
        "timezone": config.get("timezone"),
        "routing": routing,
        "people": people,
    }


def config_fingerprint(config: dict[str, Any]) -> str:
    """Fingerprint physical route inputs, excluding weights and caps."""

    return _json_hash(_canonical_config(config))


def _preference_fingerprint(config: dict[str, Any]) -> str:
    return _json_hash(
        [
            {
                "person_id": person.get("id"),
                "max_minutes": person.get("max_minutes"),
                "destinations": [
                    {
                        "id": destination.get("id"),
                        "days_per_week": destination.get("days_per_week", 1),
                    }
                    for destination in (person.get("destinations") or [])
                ],
            }
            for person in (config.get("people") or [])
        ]
    )


def _network_stamp(
    config: dict[str, Any], *, include_derived: bool = True
) -> dict[str, Any]:
    routing = _routing_settings(config)
    raw_path = routing.get("network_dir")
    if not raw_path:
        return {"network_dir": None, "files": []}
    network_dir = Path(str(raw_path)).expanduser().resolve()
    files: list[dict[str, Any]] = []
    for path in sorted(network_dir.glob("*")):
        source_input = path.suffix in {".zip", ".pbf"}
        derived_input = path.name in {"network.dat", "network_settings.json"}
        if not source_input and not (include_derived and derived_input):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        record: dict[str, Any] = {
            "name": path.name,
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }
        if path.name == "network_settings.json":
            try:
                record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                pass
        files.append(record)
    return {"network_dir": str(network_dir), "files": files}


def _source_hashes(network_dir: Path) -> dict[str, str]:
    """Hash immutable OSM/GTFS inputs once when producing a new payload."""

    hashes: dict[str, str] = {}
    for path in sorted(network_dir.iterdir()):
        if not path.is_file() or (path.suffix != ".pbf" and path.suffix != ".zip"):
            continue
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
        hashes[path.name] = digest.hexdigest()
    return hashes


def request_fingerprint(listings: Iterable[dict[str, Any]], config: dict[str, Any]) -> str:
    """Fingerprint all origin geometry, route configuration, and network files."""

    listing_rows = list(listings)
    selected_ids = _configured_listing_ids(config)
    origins = [
        {
            "id": listing.get("id"),
            "lat": listing.get("lat"),
            "lon": listing.get("lon"),
        }
        for listing in listing_rows
        if selected_ids is None or str(listing.get("id")) in selected_ids
    ]
    origins.sort(key=lambda item: str(item.get("id")))
    return _json_hash(
        {
            "schema_version": SCHEMA_VERSION,
            "engine_adapter_revision": ENGINE_ADAPTER_REVISION,
            "config_fingerprint": config_fingerprint(config),
            "origins": origins,
            # Derived network.dat/settings may be created on the first run.
            # Fingerprint source bytes only so cache identity stays stable.
            "network": _network_stamp(config, include_derived=False),
        }
    )


def routes_match(
    listings: Iterable[dict[str, Any]],
    config: dict[str, Any],
    payload: dict[str, Any] | None,
) -> bool:
    """Return whether a saved route payload is current for these inputs."""

    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        return False
    return payload.get("request_fingerprint") == request_fingerprint(listings, config)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _coordinate(lat: Any, lon: Any) -> tuple[float, float] | None:
    latitude = _finite_number(lat)
    longitude = _finite_number(lon)
    if latitude is None or longitude is None:
        return None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None
    return latitude, longitude


def _parse_date(value: Any, label: str) -> date:
    if not isinstance(value, str):
        raise RoutingError(f"{label} must be an ISO date (YYYY-MM-DD)")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise RoutingError(f"{label} must be an ISO date (YYYY-MM-DD)") from exc


_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def _parse_time(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        raise RoutingError(f"{label} must use 24-hour HH:MM")
    return value


def _positive_int(value: Any, label: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool):
        raise RoutingError(f"{label} must be an integer >= {minimum}")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise RoutingError(f"{label} must be an integer >= {minimum}") from exc
    if result != value or result < minimum:
        raise RoutingError(f"{label} must be an integer >= {minimum}")
    return result


def _configured_listing_ids(config: dict[str, Any]) -> set[str] | None:
    raw = _routing_settings(config).get("listing_ids")
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw:
        raise RoutingError("config.routing.listing_ids must be a non-empty list when set")
    identifiers = [str(value).strip() for value in raw]
    if any(not value for value in identifiers) or len(set(identifiers)) != len(identifiers):
        raise RoutingError("config.routing.listing_ids must contain unique non-empty ids")
    return set(identifiers)


def _validate_settings(config: dict[str, Any], settings: dict[str, Any]) -> None:
    engine = settings.get("engine")
    if engine not in SUPPORTED_ENGINES:
        raise RoutingError(f"config.routing.engine must be one of: {', '.join(SUPPORTED_ENGINES)}")
    if engine == "r5r":
        network_dir = settings.get("network_dir")
        if not network_dir:
            raise RoutingError("config.routing.network_dir is required for r5r (or switch engine to 'transitous' for zero-setup worldwide commutes)")
        if not Path(str(network_dir)).expanduser().is_dir():
            raise RoutingError(f"routing network directory does not exist: {network_dir}")
    elif engine == "motis":
        motis_url = str(settings.get("motis_url") or "").strip()
        parsed = urlparse_mod.urlsplit(motis_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise RoutingError("config.routing.motis_url must be a valid HTTP(S) URL for local MOTIS")
    timezone_name = config.get("timezone")
    if not isinstance(timezone_name, str) or not timezone_name:
        raise RoutingError("config.timezone is required")
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise RoutingError(f"unknown timezone: {timezone_name}") from exc
    _parse_date(settings.get("date"), "config.routing.date")
    _parse_time(settings.get("outbound_time"), "config.routing.outbound_time")
    _parse_time(settings.get("return_time"), "config.routing.return_time")
    if settings.get("arrive_by"):
        _parse_time(settings["arrive_by"], "config.routing.arrive_by")
    if _positive_int(settings.get("time_samples"), "time_samples") > 13:
        raise RoutingError("time_samples must be between 1 and 13")
    if _positive_int(settings.get("time_sample_minutes"), "time_sample_minutes") > 30:
        raise RoutingError("time_sample_minutes must be between 1 and 30")
    _positive_int(settings.get("time_window_minutes"), "time_window_minutes")
    percentile = _positive_int(settings.get("percentile"), "percentile")
    if percentile > 100:
        raise RoutingError("percentile must be between 1 and 100")
    _positive_int(settings.get("threads"), "threads")
    _positive_int(settings.get("max_memory_gb"), "max_memory_gb")
    _positive_int(settings.get("max_origins"), "max_origins")
    _positive_int(settings.get("max_trip_minutes"), "max_trip_minutes")
    _positive_int(settings.get("max_walk_minutes"), "max_walk_minutes")
    max_lts = _positive_int(settings.get("max_lts"), "max_lts")
    if max_lts > 4:
        raise RoutingError("max_lts must be between 1 and 4")
    for key in ("walk_speed_kmh", "bike_speed_kmh"):
        value = _finite_number(settings.get(key))
        if value is None or value <= 0:
            raise RoutingError(f"{key} must be a positive number")
    parking = _finite_number(settings.get("drive_parking_minutes"))
    if parking is None or parking < 0:
        raise RoutingError("drive_parking_minutes must be a non-negative number")
    _configured_listing_ids(config)


def _validate_network_cache(network_dir: Path) -> None:
    """Refuse an R5 cache older than one of its OSM/GTFS source files."""

    cache = network_dir / "network.dat"
    if not cache.is_file():
        return
    cache_mtime = cache.stat().st_mtime_ns
    newer_sources = [
        path.name
        for path in network_dir.iterdir()
        if path.is_file()
        and (path.suffix == ".pbf" or path.suffix == ".zip")
        and path.stat().st_mtime_ns > cache_mtime
    ]
    if newer_sources:
        raise RoutingError(
            "cached R5 network predates source file(s): "
            + ", ".join(sorted(newer_sources))
            + "; rebuild the network cache before routing"
        )


def _normalized_people(
    config: dict[str, Any], settings: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    people_raw = config.get("people") or []
    if not isinstance(people_raw, list):
        raise RoutingError("config.people must be a list")
    people: list[dict[str, Any]] = []
    destinations: list[dict[str, Any]] = []
    person_ids: set[str] = set()
    for person_index, person in enumerate(people_raw):
        if not isinstance(person, dict):
            raise RoutingError("each person must be an object")
        person_id = str(person.get("id") or "").strip()
        if not person_id or person_id in person_ids:
            raise RoutingError("each person needs a unique non-empty id")
        person_ids.add(person_id)
        modes = []
        for raw_mode in person.get("modes") or []:
            mode = str(raw_mode).lower()
            if mode not in SUPPORTED_MODES:
                raise RoutingError(
                    f"unsupported mode {raw_mode!r} for person {person_id}; "
                    f"choose from {', '.join(SUPPORTED_MODES)}"
                )
            if mode not in modes:
                modes.append(mode)
        if not modes:
            raise RoutingError(f"person {person_id} needs at least one allowed mode")
        maximum = person.get("max_minutes")
        if maximum is not None:
            maximum = _finite_number(maximum)
            if maximum is None or maximum < 0:
                raise RoutingError(f"max_minutes for person {person_id} must be non-negative")
        person_destinations = person.get("destinations") or []
        if not isinstance(person_destinations, list) or not person_destinations:
            raise RoutingError(f"person {person_id} needs at least one destination")
        seen_destination_ids: set[str] = set()
        normalized_destination_ids: list[str] = []
        for destination_index, destination in enumerate(person_destinations):
            if not isinstance(destination, dict):
                raise RoutingError(f"destinations for person {person_id} must be objects")
            destination_id = str(destination.get("id") or "").strip()
            if not destination_id or destination_id in seen_destination_ids:
                raise RoutingError(
                    f"destinations for person {person_id} need unique non-empty ids"
                )
            seen_destination_ids.add(destination_id)
            days = _finite_number(destination.get("days_per_week", 1))
            if days is None or not (0 <= days <= 7):
                raise RoutingError(
                    f"days_per_week for {person_id}/{destination_id} must be between 0 and 7"
                )
            route_key = f"d{person_index:04d}_{destination_index:04d}"
            route_date = _parse_date(
                destination.get("date") or settings["date"],
                f"date for {person_id}/{destination_id}",
            ).isoformat()
            outbound_time = _parse_time(
                destination.get("outbound_time") or settings["outbound_time"],
                f"outbound_time for {person_id}/{destination_id}",
            )
            return_time = _parse_time(
                destination.get("return_time") or settings["return_time"],
                f"return_time for {person_id}/{destination_id}",
            )
            # The more specific setting wins; R5 only understands departures.
            arrive_by = destination.get("arrive_by") or (
                None if destination.get("outbound_time") else settings.get("arrive_by")
            )
            if arrive_by:
                arrive_by = _parse_time(arrive_by, f"arrive_by for {person_id}/{destination_id}")
                if settings["engine"] == "r5r":
                    arrive_by = None
            destinations.append(
                {
                    "route_key": route_key,
                    "person_id": person_id,
                    "id": destination_id,
                    "name": destination.get("name") or destination_id,
                    "lat": destination.get("lat"),
                    "lon": destination.get("lon"),
                    "coordinate": _coordinate(destination.get("lat"), destination.get("lon")),
                    "days_per_week": days,
                    "date": route_date,
                    "outbound_time": outbound_time,
                    "return_time": return_time,
                    "arrive_by": arrive_by,
                    "outbound_clock": f"by {arrive_by}" if arrive_by else outbound_time,
                }
            )
            normalized_destination_ids.append(destination_id)
        people.append(
            {
                "id": person_id,
                "name": person.get("name") or person_id,
                "modes": modes,
                "max_minutes": maximum,
                "destination_ids": normalized_destination_ids,
            }
        )
    if not people:
        raise RoutingError("config.people must contain at least one person")
    return people, destinations


def _read_gtfs_rows(archive: zipfile.ZipFile, member: str) -> list[dict[str, str]]:
    try:
        raw = archive.read(member)
    except KeyError:
        return []
    text = raw.decode("utf-8-sig", errors="replace")
    return list(csv.DictReader(text.splitlines(), skipinitialspace=True))


def _gtfs_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return datetime.strptime(raw.strip(), "%Y%m%d").date()
    except ValueError:
        return None


def _inspect_gtfs_feed(path: Path, requested_dates: set[date]) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(path) as archive:
            calendar = _read_gtfs_rows(archive, "calendar.txt")
            exceptions = _read_gtfs_rows(archive, "calendar_dates.txt")
            feed_info = _read_gtfs_rows(archive, "feed_info.txt")
    except (OSError, zipfile.BadZipFile) as exc:
        raise RoutingError(f"cannot read GTFS archive {path.name}: {exc}") from exc

    starts = [_gtfs_date(row.get("start_date")) for row in calendar]
    ends = [_gtfs_date(row.get("end_date")) for row in calendar]
    exception_dates = [_gtfs_date(row.get("date")) for row in exceptions]
    start_candidates = [value for value in starts + exception_dates if value]
    end_candidates = [value for value in ends + exception_dates if value]
    coverage_start = min(start_candidates) if start_candidates else None
    coverage_end = max(end_candidates) if end_candidates else None

    exception_by_date: dict[date, list[dict[str, str]]] = {}
    for row in exceptions:
        parsed = _gtfs_date(row.get("date"))
        if parsed:
            exception_by_date.setdefault(parsed, []).append(row)
    weekdays = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    active_by_date: dict[str, int] = {}
    for requested in sorted(requested_dates):
        active: set[str] = set()
        weekday = weekdays[requested.weekday()]
        for row in calendar:
            start = _gtfs_date(row.get("start_date"))
            end = _gtfs_date(row.get("end_date"))
            if start and end and start <= requested <= end and row.get(weekday, "").strip() == "1":
                active.add(row.get("service_id", "").strip())
        for row in exception_by_date.get(requested, []):
            service_id = row.get("service_id", "").strip()
            if row.get("exception_type", "").strip() == "1":
                active.add(service_id)
            elif row.get("exception_type", "").strip() == "2":
                active.discard(service_id)
        active_by_date[requested.isoformat()] = len(active)

    info = feed_info[0] if feed_info else {}
    return {
        "file": path.name,
        "publisher": info.get("feed_publisher_name") or None,
        "version": info.get("feed_version") or None,
        "coverage_start": coverage_start.isoformat() if coverage_start else None,
        "coverage_end": coverage_end.isoformat() if coverage_end else None,
        "active_services": active_by_date,
        "coverage_known": coverage_start is not None and coverage_end is not None,
        "dates_in_range": {
            requested.isoformat(): bool(
                coverage_start and coverage_end and coverage_start <= requested <= coverage_end
            )
            for requested in sorted(requested_dates)
        },
    }


def _validate_gtfs_dates(network_dir: Path, requested_dates: set[date]) -> list[dict[str, Any]]:
    feeds = [_inspect_gtfs_feed(path, requested_dates) for path in sorted(network_dir.glob("*.zip"))]
    if not feeds:
        raise RoutingError("transit was requested but network_dir contains no GTFS .zip feeds")
    unknown = [feed["file"] for feed in feeds if not feed["coverage_known"]]
    if unknown:
        raise RoutingError(
            "cannot verify requested transit dates for GTFS feed(s): " + ", ".join(unknown)
        )
    outside = [
        f"{feed['file']} ({day})"
        for feed in feeds
        for day, valid in feed["dates_in_range"].items()
        if not valid
    ]
    if outside:
        raise RoutingError(
            "requested transit date is outside GTFS calendar coverage: " + ", ".join(outside)
        )
    return feeds


def _java_home(settings: dict[str, Any]) -> str | None:
    candidates: list[Path] = []
    if settings.get("java_home"):
        candidates.append(Path(str(settings["java_home"])).expanduser())
    if os.environ.get("JAVA_HOME"):
        candidates.append(Path(os.environ["JAVA_HOME"]).expanduser())
    candidates.extend(
        [
            Path("/opt/homebrew/opt/openjdk@21"),
            Path("/opt/homebrew/opt/openjdk"),
            Path("/usr/local/opt/openjdk@21"),
            Path("/usr/local/opt/openjdk"),
        ]
    )
    for candidate in candidates:
        variants = (candidate, candidate / "libexec/openjdk.jdk/Contents/Home")
        for variant in variants:
            if (variant / "bin/java").is_file() and (variant / "lib/server").is_dir():
                return str(variant.resolve())
    java_home_tool = Path("/usr/libexec/java_home")
    if java_home_tool.is_file():
        result = subprocess.run(
            [str(java_home_tool)], capture_output=True, text=True, check=False
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    return None


def _write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _normalize_engine_orientation(
    rows: list[dict[str, str]],
    jobs: list[dict[str, Any]],
    origin_ids: set[str],
) -> list[dict[str, str]]:
    """Correct a known r5r 2.4 direct-WALK id-column reversal when observed.

    The correction is evidence-based per job: rows are swapped only when more
    rows match the exact reverse of that job's requested point-set orientation
    than match the requested orientation. Correctly oriented modes and future
    engine versions pass through unchanged.
    """

    jobs_by_id = {job["job_id"]: job for job in jobs}
    grouped: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        grouped.setdefault(row.get("job_id", ""), []).append(dict(row))
    normalized: list[dict[str, str]] = []
    for job_id, job_rows in grouped.items():
        job = jobs_by_id.get(job_id)
        if job is None:
            raise RoutingError(f"r5r returned an unknown job id: {job_id}")
        destination_ids = set(str(job["destination_keys"]).split(";"))
        if job["direction"] == "outbound":
            expected_from, expected_to = origin_ids, destination_ids
        else:
            expected_from, expected_to = destination_ids, origin_ids
        forward = sum(
            row.get("from_id") in expected_from and row.get("to_id") in expected_to
            for row in job_rows
        )
        reverse = sum(
            row.get("from_id") in expected_to and row.get("to_id") in expected_from
            for row in job_rows
        )
        if reverse > forward:
            for row in job_rows:
                row["from_id"], row["to_id"] = row["to_id"], row["from_id"]
        normalized.extend(job_rows)
    return normalized


def _execute_r5r(
    *,
    origins: list[dict[str, Any]],
    destinations: list[dict[str, Any]],
    jobs: list[dict[str, Any]],
    config: dict[str, Any],
    settings: dict[str, Any],
    output_dir: Path,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Run all bounded matrices in one JVM and return normalized CSV rows."""

    runner = Path(__file__).with_name("r5r_runner.R")
    if not runner.is_file():
        raise RoutingError(f"bundled r5r runner is missing: {runner}")
    rscript = str(settings.get("rscript") or shutil.which("Rscript") or "")
    if not rscript:
        raise RoutingError("Rscript is required for routing but was not found")

    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="housing-r5r-", dir=output_dir) as temp_name:
        temp = Path(temp_name)
        origins_path = temp / "origins.csv"
        destinations_path = temp / "destinations.csv"
        jobs_path = temp / "jobs.csv"
        results_path = temp / "results.csv"
        metadata_path = temp / "metadata.csv"
        _write_csv(origins_path, origins, ["id", "lat", "lon"])
        _write_csv(destinations_path, destinations, ["id", "lat", "lon"])
        _write_csv(
            jobs_path,
            jobs,
            ["job_id", "direction", "mode", "departure", "destination_keys"],
        )
        command = [
            rscript,
            str(runner),
            "--network-dir",
            str(Path(str(settings["network_dir"])).expanduser().resolve()),
            "--origins",
            str(origins_path),
            "--destinations",
            str(destinations_path),
            "--jobs",
            str(jobs_path),
            "--output",
            str(results_path),
            "--metadata",
            str(metadata_path),
            "--timezone",
            str(config["timezone"]),
            "--threads",
            str(settings["threads"]),
            "--memory-gb",
            str(settings["max_memory_gb"]),
            "--time-window",
            str(settings["time_window_minutes"]),
            "--percentile",
            str(settings["percentile"]),
            "--max-trip",
            str(settings["max_trip_minutes"]),
            "--max-walk",
            str(settings["max_walk_minutes"]),
            "--walk-speed",
            str(settings["walk_speed_kmh"]),
            "--bike-speed",
            str(settings["bike_speed_kmh"]),
            "--max-lts",
            str(settings["max_lts"]),
        ]
        environment = os.environ.copy()
        java_home = _java_home(settings)
        if java_home:
            environment["JAVA_HOME"] = java_home
            environment["PATH"] = str(Path(java_home) / "bin") + os.pathsep + environment.get("PATH", "")
        try:
            process = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=int(settings["timeout_seconds"]),
                env=environment,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RoutingError(
                f"r5r exceeded the configured {settings['timeout_seconds']} second timeout"
            ) from exc
        if process.returncode != 0:
            detail = (process.stderr or process.stdout or "unknown r5r error").strip().splitlines()
            raise RoutingError("r5r failed: " + " | ".join(detail[-8:]))

        rows: list[dict[str, str]] = []
        if results_path.is_file() and results_path.stat().st_size:
            with results_path.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))
        rows = _normalize_engine_orientation(
            rows, jobs, {str(origin["id"]) for origin in origins}
        )
        metadata: dict[str, Any] = {}
        if metadata_path.is_file() and metadata_path.stat().st_size:
            with metadata_path.open(encoding="utf-8", newline="") as handle:
                metadata_rows = list(csv.DictReader(handle))
            if metadata_rows:
                metadata = metadata_rows[0]
        metadata["java_home"] = java_home
        return rows, metadata


def _build_jobs(
    destinations: list[dict[str, Any]], modes_to_compute: set[str]
) -> tuple[list[dict[str, Any]], dict[tuple[str, str, str, str], str]]:
    scenario_destinations: dict[tuple[str, str, str, str], list[str]] = {}
    for destination in destinations:
        if not destination["coordinate"]:
            continue
        for mode in sorted(modes_to_compute):
            for direction, time_key in (
                ("outbound", "outbound_clock"),
                ("return", "return_time"),
            ):
                key = (direction, mode, destination["date"], destination[time_key])
                scenario_destinations.setdefault(key, []).append(destination["route_key"])
    jobs: list[dict[str, Any]] = []
    job_lookup: dict[tuple[str, str, str, str], str] = {}
    for index, (key, destination_keys) in enumerate(sorted(scenario_destinations.items())):
        direction, mode, day, clock = key
        job_id = f"j{index:04d}"
        jobs.append(
            {
                "job_id": job_id,
                "direction": direction,
                "mode": mode,
                "departure": f"{day} {clock}:00",
                "destination_keys": ";".join(destination_keys),
            }
        )
        job_lookup[key] = job_id
    return jobs, job_lookup


def _round_minutes(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _refresh_preferences(
    payload: dict[str, Any],
    people: list[dict[str, Any]],
    destinations: list[dict[str, Any]],
    config: dict[str, Any],
) -> None:
    """Refresh cheap weights/caps without invalidating physical route geometry."""

    person_by_id = {person["id"]: person for person in people}
    destination_by_id = {
        (destination["person_id"], destination["id"]): destination
        for destination in destinations
    }
    for result in payload.get("results", []):
        person = person_by_id.get(result.get("person_id"))
        destination = destination_by_id.get(
            (result.get("person_id"), result.get("destination_id"))
        )
        if person is None or destination is None:
            continue
        daily = (
            float(result["outbound_minutes"]) + float(result["return_minutes"])
            if result.get("roundtrip_valid")
            else None
        )
        maximum = person["max_minutes"]
        result["days_per_week"] = destination["days_per_week"]
        result["daily_minutes"] = _round_minutes(daily)
        result["weekly_minutes"] = _round_minutes(daily * destination["days_per_week"] if daily is not None else None)
        result["max_minutes"] = maximum
        result["capped"] = bool(
            daily is not None
            and maximum is not None
            and max(float(result["outbound_minutes"]), float(result["return_minutes"])) > maximum
        )
    scenario_by_id = {
        (destination["person_id"], destination["id"]): destination
        for destination in destinations
    }
    for scenario in payload.get("scenarios", []):
        destination = scenario_by_id.get(
            (scenario.get("person_id"), scenario.get("destination_id"))
        )
        if destination:
            scenario["days_per_week"] = destination["days_per_week"]
    payload["preference_fingerprint"] = _preference_fingerprint(config)


def _origin_matrix(origins, destinations, jobs, config, settings, output_dir):
    """Cache matrix rows by coordinates, preserving distinct listing identities."""
    canonical = _canonical_config(config)
    canonical["routing"].pop("listing_ids", None)
    canonical["routing"].pop("max_origins", None)
    context = {"config": canonical, "network": _network_stamp(config, include_derived=False),
               "adapter": ENGINE_ADAPTER_REVISION, "jobs": jobs}
    groups = {}
    for origin in origins:
        point_id = "point-" + _json_hash([origin["lat"], origin["lon"]])[:24]
        groups.setdefault(point_id, []).append(origin)
    folder = output_dir / "points"
    cached, paths, pending = {}, {}, []
    for point_id, entries in groups.items():
        point = {**entries[0], "id": point_id}
        key = _json_hash({"context": context, "point": point})
        paths[point_id] = folder / f"{key}.json"
        if settings.get("cache") and paths[point_id].is_file():
            try:
                value = json.loads(paths[point_id].read_text(encoding="utf-8"))
                if value.get("key") == key and isinstance(value.get("rows"), list):
                    cached[point_id] = value
                    continue
            except (OSError, ValueError, AttributeError):
                pass
        pending.append(point)
    metadata = next(iter(cached.values()), {}).get("metadata", {})
    if pending:
        rows, metadata = _execute_r5r(origins=pending, destinations=destinations, jobs=jobs,
                                     config=config, settings=settings, output_dir=output_dir)
        by_point = {point["id"]: [] for point in pending}
        for row in rows:
            point_id = row["from_id"] if row["direction"] == "outbound" else row["to_id"]
            if point_id in by_point:
                by_point[point_id].append(row)
        for point in pending:
            point_id = point["id"]
            value = {"key": paths[point_id].stem, "rows": by_point[point_id], "metadata": metadata}
            cached[point_id] = value
            if settings.get("cache"):
                folder.mkdir(parents=True, exist_ok=True, mode=0o700)
                temporary = paths[point_id].with_suffix(".tmp")
                temporary.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
                temporary.replace(paths[point_id])
    expanded = []
    for point_id, entries in groups.items():
        for origin in entries:
            for raw in cached[point_id]["rows"]:
                row = dict(raw)
                row["from_id" if row["direction"] == "outbound" else "to_id"] = origin["id"]
                expanded.append(row)
    return expanded, {**metadata, "unique_origins": len(groups), "origins_computed": len(pending),
                       "origins_reused": len(groups) - len(pending)}


def _execute_motis(
    *,
    origins: list[dict[str, Any]],
    destinations: list[dict[str, Any]],
    jobs: list[dict[str, Any]],
    needed: dict[tuple[str, str], float | None],
    config: dict[str, Any],
    settings: dict[str, Any],
    output_dir: Path,
    progress: Callable[[float], None] | None = None,
    exact: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Time every home against each destination with batch requests.

    ``needed`` holds the (destination key, mode) pairs someone actually uses,
    with the longest trip they would accept, or None for no limit.
    """

    engine = settings["engine"]
    endpoint = TRANSITOUS_URL if engine == "transitous" else str(settings["motis_url"])
    decimals = int(settings.get("round_coords") or 4) if engine == "transitous" else 6
    server = matrix.CommuteMatrix(
        endpoint,
        output_dir / "motis" if settings.get("cache") else None,
        usage_dir=output_dir / "motis",
        max_trip_minutes=int(settings["max_trip_minutes"]),
        max_walk_minutes=int(settings["max_walk_minutes"]),
        samples=int(settings["time_samples"]),
        step_minutes=int(settings["time_sample_minutes"]),
    )
    started = datetime.now(timezone.utc)
    zone = ZoneInfo(str(config["timezone"]))

    def rounded(row: dict[str, Any]) -> tuple[float, float]:
        return round(float(row["lat"]), decimals), round(float(row["lon"]), decimals)

    points = {origin["id"]: rounded(origin) for origin in origins}
    homes = list(dict.fromkeys(points.values()))
    worth = None if exact is None else {point for ident, point in points.items() if ident in exact}
    anchors = {destination["id"]: rounded(destination) for destination in destinations}
    # People sharing a workplace and hours share a leg, and a transit answer
    # already includes the walk, so list what to ask before asking.
    wanted: dict[tuple, float | None] = {}
    uses: list[tuple[dict[str, Any], str, tuple]] = []
    for job in sorted(jobs, key=lambda job: job["mode"] != "transit"):
        for key in job["destination_keys"].split(";"):
            if (key, job["mode"]) not in needed or key not in anchors:
                continue
            place = (anchors[key], job["direction"], job["departure"])
            walk_included = job["mode"] == "walk" and (*place, "transit") in wanted
            leg = (*place, "transit" if walk_included else job["mode"])
            cap = needed[(key, job["mode"])]
            wanted[leg] = cap if leg not in wanted else None if None in (cap, wanted[leg]) else max(cap, wanted[leg])
            uses.append((job, key, leg))

    legs: dict[tuple, dict] = {}
    for index, leg in enumerate(wanted):
        anchor, direction, departure, mode = leg
        day, clock = departure.split(" ", 1)
        legs[leg] = server.leg(
            mode,
            anchor,
            homes,
            datetime.fromisoformat(f"{day}T{clock.removeprefix('by ')}").replace(tzinfo=zone),
            to_one=direction == "outbound",
            arrive_by=clock.startswith("by "),
            enough=wanted[leg],
            exact=worth,
            progress=(lambda part, index=index: progress((index + part) / len(wanted))) if progress else None,
        )

    rows: list[dict[str, Any]] = []
    transit_asked = transit_found = failed = 0
    for job, key, leg in uses:
        mode, outbound, times = job["mode"], job["direction"] == "outbound", legs[leg]
        for origin_id, point in points.items():
            row = {
                "job_id": job["job_id"],
                "direction": job["direction"],
                "mode": mode,
                "from_id": origin_id if outbound else key,
                "to_id": key if outbound else origin_id,
            }
            found = times.get(point)
            if found is None:
                failed += 1
                rows.append({**row, "minutes": None, "failed": True})
                continue
            minutes = bad_day = found.get(mode)
            on_foot = False
            rough = bool(found.get("rough"))
            if mode == "transit":
                transit_asked += 1
                transit_found += minutes is not None
                walk = found.get("walk")
                bad_day = found.get("bad_day")
                if walk is not None and (minutes is None or walk < minutes):
                    minutes, on_foot = walk, True
                if walk is not None and (bad_day is None or walk < bad_day):
                    bad_day = walk
            elif mode == "drive":
                bad_day = None  # Free-flow speeds say nothing about traffic.
            rows.append({**row, "minutes": minutes, "bad_day_minutes": None if rough else bad_day, "on_foot": on_foot, "rough": rough})
    if failed and failed == len(rows):
        raise RoutingError(
            "commute times are unavailable right now: " + "; ".join(server.errors or ["no answer"])
        )
    warnings = []
    if failed:
        warnings.append(
            f"{failed} commute legs could not be timed ({'; '.join(server.errors)}). "
            "The rest are saved; run it again to fill the gaps."
        )
    if transit_asked and not transit_found:
        warnings.append(NO_TIMETABLE)
    return rows, {
        "endpoint": server.base,
        "matrix_revision": matrix.REVISION,
        "requests_made": server.requests_made,
        "cache_hits": server.cache_hits,
        "rough_homes": server.rough_homes,
        "batched": not server.used_plan_fallback,
        "seconds": round((datetime.now(timezone.utc) - started).total_seconds(), 1),
        "unique_origins": len(homes),
        "failed_legs": failed,
        "warnings": warnings,
        "coord_precision_decimals": decimals,
    }


def _still_current(payload: dict[str, Any], config: dict[str, Any], settings: dict[str, Any]) -> bool:
    """Whether running again would only repeat a saved MOTIS answer."""

    if settings["engine"] == "r5r":
        return True
    metadata = (payload.get("engine") or {}).get("metadata") or {}
    if metadata.get("matrix_revision") != matrix.REVISION:
        return False
    if (config.get("routing") or {}).get("date"):
        return True
    today = datetime.now(ZoneInfo(str(config["timezone"]))).date().isoformat()
    return all(str(scenario.get("date")) >= today for scenario in payload.get("scenarios", []))


def _longest_accepted(people: list[dict[str, Any]], destinations: list[dict[str, Any]]) -> dict[tuple[str, str], float | None]:
    """The longest trip anyone accepts for each destination and mode. None when someone has no limit."""
    longest: dict[tuple[str, str], float | None] = {}
    caps = {person["id"]: person for person in people}
    for destination in destinations:
        person = caps[destination["person_id"]]
        for mode in person["modes"]:
            key, cap = (destination["route_key"], mode), person["max_minutes"]
            longest[key] = cap if key not in longest else None if None in (cap, longest[key]) else max(cap, longest[key])
    return longest


def compute_routes(
    listings: Iterable[dict[str, Any]],
    config: dict[str, Any],
    output_dir: Path,
    *,
    progress: Callable[[float], None] | None = None,
    exact: set[str] | None = None,
) -> dict[str, Any]:
    """Compute requested multi-person routes via Transitous/MOTIS (wherever it has timetables) or local R5.

    ``progress`` is called with a rising fraction (0 to 1) on the MOTIS engines. There, ``exact`` names the only
    homes worth an exact time, and a long list's other homes get a rough one, which costs a few requests in all.
    """

    listing_rows = list(listings)
    listing_ids: set[str] = set()
    normalized_listings: list[dict[str, Any]] = []
    for listing in listing_rows:
        listing_id = str(listing.get("id") or "").strip()
        if not listing_id or listing_id in listing_ids:
            raise RoutingError("listings need unique non-empty ids")
        listing_ids.add(listing_id)
        normalized_listings.append(
            {
                "id": listing_id,
                "lat": listing.get("lat"),
                "lon": listing.get("lon"),
                "coordinate": _coordinate(listing.get("lat"), listing.get("lon")),
            }
        )
    settings = _routing_settings(config)
    _validate_settings(config, settings)
    engine = settings["engine"]
    network_dir = Path(str(settings["network_dir"])).expanduser().resolve() if engine == "r5r" else None
    if network_dir is not None:
        _validate_network_cache(network_dir)
    people, destinations = _normalized_people(config, settings)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    selected_ids = _configured_listing_ids(config)
    if selected_ids is not None:
        missing_ids = selected_ids - listing_ids
        if missing_ids:
            raise RoutingError(
                "config.routing.listing_ids not found in listings: "
                + ", ".join(sorted(missing_ids))
            )
        scoped_listings = [row for row in normalized_listings if row["id"] in selected_ids]
    else:
        scoped_listings = normalized_listings
    max_origins = int(settings["max_origins"])
    if len(scoped_listings) > max_origins:
        raise RoutingError(
            f"routing request has {len(scoped_listings)} origins, above max_origins={max_origins}; "
            "set config.routing.listing_ids to the shortlist or explicitly raise max_origins"
        )

    fingerprint = request_fingerprint(listing_rows, config)
    cache_path = output_dir / "cache" / f"{fingerprint}.json"
    if bool(settings.get("cache")) and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cached = None
        if routes_match(listing_rows, config, cached) and _still_current(cached, config, settings):
            payload = deepcopy(cached)
            _refresh_preferences(payload, people, destinations, config)
            payload["cache"] = {"hit": True, "key": fingerprint}
            return payload

    requested_modes = {mode for person in people for mode in person["modes"]}
    modes_to_compute = set(requested_modes)
    if "drive" in modes_to_compute and not bool(settings.get("drive_enabled")):
        modes_to_compute.remove("drive")
    valid_origins = [
        {"id": listing["id"], "lat": listing["coordinate"][0], "lon": listing["coordinate"][1]}
        for listing in scoped_listings
        if listing["coordinate"]
    ]
    valid_destinations = [
        {"id": destination["route_key"], "lat": destination["coordinate"][0], "lon": destination["coordinate"][1]}
        for destination in destinations
        if destination["coordinate"]
    ]
    jobs, job_lookup = _build_jobs(destinations, modes_to_compute)

    requested_dates = {
        _parse_date(destination["date"], "destination date")
        for destination in destinations
    }
    gtfs_feeds: list[dict[str, Any]] = []
    if engine == "r5r" and "transit" in modes_to_compute and network_dir is not None:
        gtfs_feeds = _validate_gtfs_dates(
            network_dir, requested_dates
        )

    matrix_rows: list[dict[str, Any]] = []
    engine_metadata: dict[str, Any] = {}
    if valid_origins and valid_destinations and jobs:
        if engine == "r5r":
            matrix_rows, engine_metadata = _origin_matrix(
                origins=valid_origins,
                destinations=valid_destinations,
                jobs=jobs,
                config=config,
                settings=settings,
                output_dir=output_dir,
            )
        else:
            matrix_rows, engine_metadata = _execute_motis(
                origins=valid_origins,
                destinations=valid_destinations,
                jobs=jobs,
                needed=_longest_accepted(people, destinations),
                exact=exact,
                config=config,
                settings=settings,
                output_dir=output_dir,
                progress=progress,
            )
    warnings = list(engine_metadata.pop("warnings", []))
    if engine == "r5r" and (
        settings.get("arrive_by") or any(d.get("arrive_by") for p in config["people"] for d in p["destinations"])
    ):
        warnings.append("R5 times departures only: arrive_by was ignored and outbound_time used.")

    times: dict[tuple[str, str, str, str], float] = {}
    bad_days: dict[tuple[str, str, str, str], float] = {}
    failures: set[tuple[str, str, str, str]] = set()
    on_foot: set[tuple[str, str, str, str]] = set()
    rough: set[tuple[str, str, str, str]] = set()
    for row in matrix_rows:
        row_key = (row["job_id"], row["direction"], row["from_id"], row["to_id"])
        if row.get("failed"):
            failures.add(row_key)
        value = _finite_number(row.get("minutes"))
        if value is None or value < 0:
            continue
        times[row_key] = value
        if row.get("on_foot"):
            on_foot.add(row_key)
        if row.get("rough"):
            rough.add(row_key)
        bad_day = _finite_number(row.get("bad_day_minutes"))
        if bad_day is not None:
            bad_days[row_key] = max(value, bad_day)

    person_by_id = {person["id"]: person for person in people}
    results: list[dict[str, Any]] = []
    parking = float(settings["drive_parking_minutes"])
    transit_model_name = "r5_walk_transit" if engine == "r5r" else f"{engine}_walk_transit"
    for listing in scoped_listings:
        for destination in destinations:
            person = person_by_id[destination["person_id"]]
            for mode in person["modes"]:
                outbound: float | None = None
                returned: float | None = None
                bad_outbound: float | None = None
                bad_return: float | None = None
                reason: str | None = None
                walked = guessed = False
                if not listing["coordinate"]:
                    reason = "listing_coordinates_missing"
                elif not destination["coordinate"]:
                    reason = "destination_coordinates_missing"
                elif mode == "drive" and not bool(settings.get("drive_enabled")):
                    reason = "drive_requires_explicit_opt_in"
                else:
                    outbound_key = (
                        "outbound",
                        mode,
                        destination["date"],
                        destination["outbound_clock"],
                    )
                    return_key = (
                        "return",
                        mode,
                        destination["date"],
                        destination["return_time"],
                    )
                    outbound_job = job_lookup[outbound_key]
                    return_job = job_lookup[return_key]
                    outbound_leg = (outbound_job, "outbound", listing["id"], destination["route_key"])
                    return_leg = (return_job, "return", destination["route_key"], listing["id"])
                    outbound, bad_outbound = times.get(outbound_leg), bad_days.get(outbound_leg)
                    returned, bad_return = times.get(return_leg), bad_days.get(return_leg)
                    if mode == "drive":
                        if outbound is not None:
                            outbound += parking
                        if returned is not None:
                            returned += parking
                    walked = all(leg in on_foot for leg in (outbound_leg, return_leg) if leg in times)
                    guessed = outbound_leg in rough or return_leg in rough
                    if outbound_leg in failures or return_leg in failures:
                        reason = "routing_request_failed"
                    elif outbound is None and returned is None:
                        reason = "route_not_found"
                    elif outbound is None:
                        reason = "outbound_route_not_found"
                    elif returned is None:
                        reason = "return_route_not_found"

                roundtrip_valid = outbound is not None and returned is not None
                daily = outbound + returned if roundtrip_valid else None
                weekly = daily * destination["days_per_week"] if daily is not None else None
                result = {
                    "listing_id": listing["id"],
                    "person_id": destination["person_id"],
                    "destination_id": destination["id"],
                    "mode": mode,
                    "model": (
                        "free_flow_osm_plus_parking"
                        if mode == "drive"
                        else transit_model_name
                        if mode == "transit"
                        else "osm_network"
                    ),
                    "date": destination["date"],
                    "outbound_time": destination["outbound_time"],
                    "return_time": destination["return_time"],
                    "arrive_by": destination["arrive_by"],
                    "outbound_minutes": _round_minutes(outbound),
                    "return_minutes": _round_minutes(returned),
                    "outbound_bad_day_minutes": _round_minutes(bad_outbound),
                    "return_bad_day_minutes": _round_minutes(bad_return),
                    "outbound_available": outbound is not None,
                    "return_available": returned is not None,
                    "available": roundtrip_valid,
                    "roundtrip_valid": roundtrip_valid,
                    "unavailable_reason": reason,
                    # The fastest way with public transport is to walk, so this row says nothing about the timetable.
                    "on_foot": bool(walked and (outbound is not None or returned is not None)),
                    # Clearly past the limit, so measured from the nearest stops and not door to door.
                    **({"rough": True} if guessed else {}),
                    "days_per_week": destination["days_per_week"],
                    "daily_minutes": _round_minutes(daily),
                    "weekly_minutes": _round_minutes(weekly),
                    "max_minutes": person["max_minutes"],
                    "capped": bool(
                        roundtrip_valid
                        and person["max_minutes"] is not None
                        and max(outbound, returned) > person["max_minutes"]
                    ),
                    "percentile": settings["percentile"] if engine == "r5r" else None,
                    "time_window_minutes": (
                        1 if mode != "transit"
                        else settings["time_window_minutes"] if engine == "r5r"
                        else (settings["time_samples"] - 1) * settings["time_sample_minutes"] or 1
                    ),
                    "parking_minutes_per_leg": parking if mode == "drive" else 0,
                }
                results.append(result)

    missing_count = sum(not result["roundtrip_valid"] for result in results)
    engine_label = {
        "r5r": ("R5 via r5r", "local_osm_gtfs"),
        "transitous": ("Transitous (MOTIS)", "public_motis_osm_gtfs"),
        "motis": ("MOTIS (local)", "local_motis_osm_gtfs"),
    }[engine]
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "success" if missing_count == 0 else "partial",
        "config_fingerprint": config_fingerprint(config),
        "preference_fingerprint": _preference_fingerprint(config),
        "request_fingerprint": fingerprint,
        "cache": {"hit": False, "key": fingerprint},
        "warnings": warnings,
        "engine": {
            "name": engine_label[0],
            "method": engine_label[1],
            "metadata": engine_metadata,
        },
        "provenance": {
            "timezone": config["timezone"],
            "network": _network_stamp(config) if engine == "r5r" else {"engine": engine},
            "source_sha256": _source_hashes(network_dir) if network_dir is not None else {},
            "gtfs_feeds": gtfs_feeds,
            "route_models": {
                "walk": "OSM street network",
                "bike": f"OSM street network, maximum LTS {settings['max_lts']}" if engine == "r5r" else "OSM cycling network via MOTIS",
                "transit": "R5 walk plus scheduled-transit option with walking access and egress" if engine == "r5r" else "MOTIS scheduled transit plus walking: median door-to-door trip across the sampled times; the bad-day figure is the longest sample with waiting included",
                "drive": "OSM free-flow time; no rush-hour traffic; parking overhead added per leg",
            },
            "park_and_ride": "not_implemented",
            "attribution": "https://transitous.org/sources/" if engine == "transitous" else None,
        },
        "scenarios": [
            {
                "person_id": destination["person_id"],
                "destination_id": destination["id"],
                "date": destination["date"],
                "outbound_time": destination["outbound_time"],
                "return_time": destination["return_time"],
                "arrive_by": destination["arrive_by"],
                "days_per_week": destination["days_per_week"],
            }
            for destination in destinations
        ],
        "results": results,
        "summary": {
            "result_count": len(results),
            "available_roundtrips": len(results) - missing_count,
            "unavailable_roundtrips": missing_count,
            "origin_count": len(scoped_listings),
            "excluded_origin_count": len(normalized_listings) - len(scoped_listings),
        },
    }
    if bool(settings.get("cache")) and not failures and not rough:  # Rough figures hold for these limits only.
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def _modes_with_answers(results: list[dict[str, Any]]) -> set[tuple[str, str, str]]:
    """The (person, destination, mode) combinations the router found at least one trip for, from any home.

    A home without a trip is only out of reach if the router knows how to get to that workplace at all.
    A transit row that is really a walk is not a sign of a timetable.
    """
    walks = {
        (str(r.get("listing_id")), str(r.get("person_id")), str(r.get("destination_id"))): (r.get("outbound_minutes"), r.get("return_minutes"))
        for r in results if isinstance(r, dict) and str(r.get("mode", "")).lower() == "walk"
    }
    found = set()
    for r in results:
        if not isinstance(r, dict):
            continue
        times = (r.get("outbound_minutes"), r.get("return_minutes"))
        if all(_finite_number(value) is None for value in times):
            continue
        person, destination, mode = str(r.get("person_id")), str(r.get("destination_id")), str(r.get("mode", "")).lower()
        if mode == "transit":
            walked = r.get("on_foot")
            if walked is None:  # Saved before rows said so.
                walked = walks.get((str(r.get("listing_id")), person, destination)) == times
            if walked:
                continue
        found.add((person, destination, mode))
    return found


def _unanswered(rows: list[dict[str, Any]], key: tuple[str, str], modes: Iterable[str], answers: set[tuple[str, str, str]]) -> bool:
    """Whether some allowed mode might still have a trip we do not know about: it failed, was never asked, or has no timetable."""
    asked = [r for r in rows if str(r.get("mode", "")).lower() in modes and r.get("unavailable_reason") != "drive_requires_explicit_opt_in"]
    if not asked:
        return True
    for r in asked:
        mode, reason = str(r.get("mode", "")).lower(), str(r.get("unavailable_reason") or "")
        if reason == "routing_request_failed" or reason.endswith("coordinates_missing"):
            return True
        if reason == "route_not_found" and (*key, mode) not in answers and (mode != "walk" or len(asked) == 1):
            return True
    return False


def settle(person: dict[str, Any]) -> dict[str, Any]:
    """Decide where one person stands from ``max_minutes`` and what is known. rank.js repeats this for edited caps.

    ``status`` is "timed" (within the cap, or no cap), "over", "no_trip" (the router knows this workplace and found no
    way there) or "unknown" (a request failed, the home has no location, or there is no timetable for the workplace).
    ``partial`` is there when some answer is missing. A trip that is over the cap settles nothing while a faster mode
    is unanswered, so such a person is unknown rather than over.
    """
    cap, partial = person["max_minutes"], person.get("partial")
    if partial:
        settled, pending = partial["settled_worst"], partial["pending_worst"]
        over = cap is not None and settled is not None and settled > cap
        complete = not partial["no_trip"] and not partial["missing"] and not (cap is not None and pending is not None and pending > cap)
        for key in ("best_mode", "daily_minutes", "weekly_minutes", "worst_leg_minutes", "bad_day_leg_minutes"):
            person[key] = partial[key] if complete else None
        if over and not complete:
            person["worst_leg_minutes"] = settled
        person["status"] = "no_trip" if partial["no_trip"] else "over" if over else "timed" if complete else "unknown"
    else:
        complete = True
        worst = person["worst_leg_minutes"]
        person["status"] = "over" if cap is not None and worst is not None and worst > cap else "timed"
    bad_day = person["bad_day_leg_minutes"]
    person.update(complete=complete, over_cap=person["status"] == "over",
                  bad_day_over_cap=bool(complete and cap is not None and bad_day is not None and bad_day > cap))
    return person


def rank_listings(
    listings: Iterable[dict[str, Any]],
    people: Iterable[dict[str, Any]],
    route_payload: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Rank listings from complete, same-mode round trips.

    For each destination, the fastest allowed mode with both directional legs
    is selected.  ``days_per_week`` weights weekly totals. ``max_minutes`` is
    a one-way cap and is compared with the worst selected directional leg on a
    typical day; ``bad_day_leg_minutes`` reports the unlucky-timing version of
    that leg, or null when the routes carry none.
    """

    results = route_payload.get("results", []) if isinstance(route_payload, dict) else []
    route_index: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for result in results:
        if not isinstance(result, dict):
            continue
        key = (
            str(result.get("listing_id")),
            str(result.get("person_id")),
            str(result.get("destination_id")),
        )
        route_index.setdefault(key, []).append(result)

    answers = _modes_with_answers(results)
    people_rows = list(people)
    rankings: list[dict[str, Any]] = []
    for listing in listings:
        listing_id = str(listing.get("id"))
        person_summaries: list[dict[str, Any]] = []
        missing_routes: list[dict[str, str]] = []
        for person in people_rows:
            person_id = str(person.get("id"))
            allowed_modes = [str(mode).lower() for mode in (person.get("modes") or [])]
            mode_order = {mode: index for index, mode in enumerate(allowed_modes)}
            maximum = _finite_number(person.get("max_minutes"))
            destination_summaries: list[dict[str, Any]] = []
            total_weekly = 0.0
            total_days = 0.0
            worst_leg = 0.0
            bad_day_leg: float | None = 0.0
            settled_worst: float | None = None
            pending_worst: float | None = None
            missing = no_trip = guessed = False
            for destination in person.get("destinations") or []:
                destination_id = str(destination.get("id"))
                days = _finite_number(destination.get("days_per_week", 1))
                days = days if days is not None and days >= 0 else 0.0
                if days == 0:
                    destination_summaries.append(
                        {
                            "destination_id": destination_id,
                            "complete": True,
                            "ignored_zero_weight": True,
                            "best_mode": None,
                            "outbound_mode": None,
                            "return_mode": None,
                            "outbound_minutes": None,
                            "return_minutes": None,
                            "outbound_bad_day_minutes": None,
                            "return_bad_day_minutes": None,
                            "daily_minutes": 0.0,
                            "weekly_minutes": 0.0,
                            "days_per_week": 0.0,
                        }
                    )
                    continue
                route_rows = route_index.get((listing_id, person_id, destination_id), [])
                pending = _unanswered(route_rows, (person_id, destination_id), mode_order, answers)
                candidates: list[dict[str, Any]] = []
                # A personal bicycle or car must be used in both directions so
                # it is available for the return. Walk and transit have no such
                # custody constraint and can be selected independently by leg.
                for result in route_rows:
                    mode = str(result.get("mode", "")).lower()
                    outbound = _finite_number(result.get("outbound_minutes"))
                    returned = _finite_number(result.get("return_minutes"))
                    if (
                        mode in {"bike", "drive"}
                        and mode in mode_order
                        and result.get("roundtrip_valid") is True
                        and outbound is not None
                        and returned is not None
                    ):
                        candidates.append(
                            {
                                "outbound_mode": mode,
                                "return_mode": mode,
                                "_outbound": outbound,
                                "_return": returned,
                                "_daily": outbound + returned,
                            }
                        )
                flexible = {"walk", "transit"}.intersection(mode_order)
                outbound_options: list[tuple[str, float]] = []
                return_options: list[tuple[str, float]] = []
                for result in route_rows:
                    mode = str(result.get("mode", "")).lower()
                    if mode not in flexible:
                        continue
                    outbound = _finite_number(result.get("outbound_minutes"))
                    returned = _finite_number(result.get("return_minutes"))
                    if outbound is not None:
                        outbound_options.append((mode, outbound))
                    if returned is not None:
                        return_options.append((mode, returned))
                for outbound_mode, outbound in outbound_options:
                    for return_mode, returned in return_options:
                        candidates.append(
                            {
                                "outbound_mode": outbound_mode,
                                "return_mode": return_mode,
                                "_outbound": outbound,
                                "_return": returned,
                                "_daily": outbound + returned,
                            }
                        )
                if not candidates:
                    missing = missing or pending
                    no_trip = no_trip or not pending
                    missing_routes.append(
                        {
                            "person_id": person_id,
                            "destination_id": destination_id,
                            "reason": "not_answered" if pending else "no_valid_roundtrip_with_allowed_modes",
                        }
                    )
                    destination_summaries.append(
                        {
                            "destination_id": destination_id,
                            "complete": False,
                            "best_mode": None,
                            "outbound_mode": None,
                            "return_mode": None,
                            "outbound_minutes": None,
                            "return_minutes": None,
                            "outbound_bad_day_minutes": None,
                            "return_bad_day_minutes": None,
                            "daily_minutes": None,
                            "weekly_minutes": None,
                            "days_per_week": days,
                        }
                    )
                    continue
                for candidate in candidates:
                    candidate["_cap_compliant"] = bool(
                        maximum is None
                        or max(candidate["_outbound"], candidate["_return"]) <= maximum
                    )
                candidates.sort(
                    key=lambda item: (
                        not item["_cap_compliant"],
                        item["_daily"],
                        mode_order.get(item["outbound_mode"], 999),
                        mode_order.get(item["return_mode"], 999),
                    )
                )
                selected = candidates[0]
                guessed = guessed or any(r.get("rough") and str(r.get("mode", "")).lower() in (selected["outbound_mode"], selected["return_mode"]) for r in route_rows)
                weekly = selected["_daily"] * days
                total_weekly += weekly
                total_days += days
                longest = max(selected["_outbound"], selected["_return"])
                worst_leg = max(worst_leg, longest)
                if pending:
                    pending_worst = max(pending_worst or 0.0, longest)
                else:
                    settled_worst = max(settled_worst or 0.0, longest)
                bad_days = {
                    str(result.get("mode", "")).lower(): (
                        _finite_number(result.get("outbound_bad_day_minutes")),
                        _finite_number(result.get("return_bad_day_minutes")),
                    )
                    for result in route_rows
                }
                bad_outbound = bad_days[selected["outbound_mode"]][0]
                bad_return = bad_days[selected["return_mode"]][1]
                bad_day_leg = (
                    None if None in (bad_day_leg, bad_outbound, bad_return)
                    else max(bad_day_leg, bad_outbound, bad_return)
                )
                selected_mode = (
                    selected["outbound_mode"]
                    if selected["outbound_mode"] == selected["return_mode"]
                    else f"{selected['outbound_mode']}/{selected['return_mode']}"
                )
                destination_summaries.append(
                    {
                        "destination_id": destination_id,
                        "complete": True,
                        "best_mode": selected_mode,
                        "outbound_mode": selected["outbound_mode"],
                        "return_mode": selected["return_mode"],
                        "outbound_minutes": _round_minutes(selected["_outbound"]),
                        "return_minutes": _round_minutes(selected["_return"]),
                        "outbound_bad_day_minutes": _round_minutes(bad_outbound),
                        "return_bad_day_minutes": _round_minutes(bad_return),
                        "daily_minutes": _round_minutes(selected["_daily"]),
                        "weekly_minutes": _round_minutes(weekly),
                        "days_per_week": days,
                    }
                )
            selected_modes = {
                destination["best_mode"]
                for destination in destination_summaries
                if destination["complete"] and destination["best_mode"] is not None
            }
            best_mode = next(iter(selected_modes)) if len(selected_modes) == 1 else "mixed" if selected_modes else None
            summary = {
                "best_mode": best_mode,
                "daily_minutes": _round_minutes(total_weekly / total_days) if total_days > 0 else 0.0,
                "weekly_minutes": _round_minutes(total_weekly),
                "worst_leg_minutes": _round_minutes(worst_leg),
                "bad_day_leg_minutes": _round_minutes(bad_day_leg),
            }
            person_row = {"person_id": person_id, **summary, "max_minutes": maximum, "destinations": destination_summaries}
            if missing or no_trip or pending_worst is not None:
                person_row["partial"] = {
                    **summary,
                    "settled_worst": _round_minutes(settled_worst),
                    "pending_worst": _round_minutes(pending_worst),
                    "missing": missing,
                    "no_trip": no_trip,
                }
            if guessed:
                person_row["rough"] = True
            person_summaries.append(settle(person_row))

        complete = bool(person_summaries) and all(person["complete"] for person in person_summaries)
        weekly_values = [
            float(person["weekly_minutes"])
            for person in person_summaries
            if person["weekly_minutes"] is not None
        ]
        over_cap_people = [person["person_id"] for person in person_summaries if person["over_cap"]]
        rankings.append(
            {
                "listing_id": listing_id,
                "complete": complete,
                "missing_routes": missing_routes,
                "people": person_summaries,
                "mean_weekly_minutes": _round_minutes(sum(weekly_values) / len(weekly_values))
                if complete and weekly_values
                else None,
                "worst_person_weekly_minutes": _round_minutes(max(weekly_values))
                if complete and weekly_values
                else None,
                "over_cap_people": over_cap_people,
                "over_cap_count": len(over_cap_people),
                "no_trip_people": [person["person_id"] for person in person_summaries if person["status"] == "no_trip"],
                "untimed_people": [person["person_id"] for person in person_summaries if person["status"] == "unknown"],
            }
        )

    rankings.sort(
        key=lambda row: (
            not row["complete"],
            row["over_cap_count"],
            row["mean_weekly_minutes"] if row["mean_weekly_minutes"] is not None else math.inf,
            row["worst_person_weekly_minutes"]
            if row["worst_person_weekly_minutes"] is not None
            else math.inf,
            row["listing_id"],
        )
    )
    return rankings
