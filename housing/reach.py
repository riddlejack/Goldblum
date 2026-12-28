"""How far each person can live from work: a minutes-to-work point cloud for the map's commute zones.

Transit asks Transitous (or a local MOTIS server) once per workplace for every stop that reaches it in time.
Walking, cycling and driving time a grid of points around the workplace instead. Nothing is requested until
``reach`` is called, and each answer is cached in the private workspace.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import threading
from urllib import error, parse, request
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from . import __version__

API = "https://api.transitous.org/api/v1/"
USER_AGENT = f"goldblum/{__version__} (open-source apartment commute tool; https://github.com/riddlejack/goldblum)"
TIMEOUT_SECONDS = 60
MAX_RESPONSE_BYTES = 40 * 1024 * 1024
MAX_MANY = 120  # Transitous accepts at most 128 points in one one-to-many request.
GRID_SIDE = 22
FEW_STOPS = 30  # Milwaukee, whose own buses are missing, still reaches 15 in half an hour by other lines. Nashville reaches 244.
# Straight-line reach in km/h, generous so the grid covers everywhere the person could get to.
SPEEDS = {"walk": 4.5, "bike": 15.0, "drive": 50.0}
PROFILES = {"walk": "WALK", "bike": "BIKE", "drive": "CAR"}
_lock = threading.Lock()


def commute_date(config: dict, today: date | None = None) -> str:
    """The configured commute day if it is still ahead, otherwise an ordinary Tuesday.

    Skips late December, when many agencies run holiday timetables.
    """
    if today is None:
        today = datetime.now(ZoneInfo(config.get("timezone") or "UTC")).date()
    saved = (config.get("routing") or {}).get("date")
    if isinstance(saved, str):
        try:
            if date.fromisoformat(saved) >= today:
                return saved
        except ValueError:
            pass
    day = today + timedelta(days=(1 - today.weekday()) % 7 or 7)
    while (day.month, day.day) >= (12, 20) or (day.month, day.day) <= (1, 3):
        day += timedelta(days=7)
    return day.isoformat()


def _api_base(config: dict) -> str:
    routing = config.get("routing") or {}
    engine = routing.get("engine") or ("r5r" if routing.get("network_dir") else "transitous")
    if engine == "transitous":
        return API
    if engine == "motis" and routing.get("motis_url"):
        parts = urlsplit(str(routing["motis_url"]))
        return f"{parts.scheme}://{parts.netloc}{parts.path.split('/api/')[0].rstrip('/')}/api/v1/"
    raise ValueError("Commute zones need the Transitous or MOTIS engine; this search is set to local R5, so nothing was sent.")


def _get(url: str):
    try:
        with request.urlopen(request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}),
                             timeout=TIMEOUT_SECONDS) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except error.HTTPError as exc:
        raise RuntimeError(f"The transit router answered HTTP {exc.code}") from None
    except (error.URLError, TimeoutError, OSError):
        raise RuntimeError("The transit router could not be reached") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise RuntimeError("The transit router's answer was too large")
    try:
        return json.loads(body)
    except ValueError:
        raise RuntimeError("The transit router sent an unreadable answer") from None


def thin(points, cell_m: float = 100.0) -> list[list]:
    """Keep the quickest point in each cell of about ``cell_m`` metres."""
    best: dict[tuple[int, int], list] = {}
    step = cell_m / 111_320
    for lat, lon, minutes in points:
        row = math.floor(lat / step)
        lon_step = step / max(0.05, math.cos(math.radians(row * step)))
        key = (row, math.floor(lon / lon_step))
        if key not in best or minutes < best[key][2]:
            best[key] = [round(lat, 5), round(lon, 5), int(minutes)]
    return sorted(best.values(), key=lambda p: (p[2], p[0], p[1]))


def _transit(base: str, lat: float, lon: float, arrive: str, limit: int) -> list[list]:
    answer = _get(base + "one-to-all?" + parse.urlencode({
        "one": f"{lat},{lon}", "time": arrive, "arriveBy": "true", "maxTravelTime": limit,
        "maxPreTransitTime": 1200, "maxPostTransitTime": 1200,
    }, safe=",:"))
    found = answer.get("all") if isinstance(answer, dict) else None
    if not isinstance(found, list):
        raise RuntimeError("The transit router sent an unexpected answer")
    points = [(lat, lon, 0)]
    for item in found:
        place = item.get("place") or {}
        values = (place.get("lat"), place.get("lon"), item.get("duration"))
        if all(isinstance(v, (int, float)) and math.isfinite(v) for v in values):
            points.append((values[0], values[1], math.ceil(values[2])))
    return thin(points)


def _grid(base: str, lat: float, lon: float, mode: str, limit: int) -> tuple[list[list], int]:
    radius = min(60.0, limit / 60 * SPEEDS[mode]) * 1000
    spacing = 2 * radius / (GRID_SIDE - 1)
    points = []
    for i in range(GRID_SIDE):
        for j in range(GRID_SIDE):
            north, east = -radius + i * spacing, -radius + j * spacing
            if math.hypot(north, east) <= radius * 1.02:
                points.append((round(lat + north / 111_320, 4),
                               round(lon + east / (111_320 * max(0.05, math.cos(math.radians(lat)))), 4)))
    reached = [(lat, lon, 0)]
    for start in range(0, len(points), MAX_MANY):
        batch = points[start:start + MAX_MANY]
        answer = _get(base + "one-to-many?" + parse.urlencode({
            "one": f"{lat};{lon}", "many": ",".join(f"{a};{b}" for a, b in batch), "mode": PROFILES[mode],
            "max": limit * 60, "maxMatchingDistance": 250, "arriveBy": "true",
        }, safe=",;"))
        if not isinstance(answer, list) or len(answer) != len(batch):
            raise RuntimeError("The transit router sent an unexpected answer")
        for (a, b), item in zip(batch, answer):
            seconds = item.get("duration") if isinstance(item, dict) else None
            if isinstance(seconds, (int, float)) and math.isfinite(seconds) and seconds <= limit * 60:
                reached.append((a, b, math.ceil(seconds / 60)))
    return thin(reached), round(spacing)


def has_timetable(config: dict, spots) -> bool | None:
    """Whether the router knows any local bus or train here: one request, or one more where a workplace has none nearby.

    None means it could not be asked. Long-distance coaches and a line or two leave a few stops, which is not a way to commute.
    """
    arrive = datetime.fromisoformat(f"{commute_date(config)}T09:00:00").replace(tzinfo=ZoneInfo(config.get("timezone") or "UTC"))
    try:
        base = _api_base(config)
        return any(len(_transit(base, round(lat, 4), round(lon, 4), arrive.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), 30)) > FEW_STOPS
                   for lat, lon in spots)
    except (RuntimeError, ValueError):
        return None


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
    if os.name == "posix":
        temp.chmod(0o600)
    temp.replace(path)


def reach(workspace: Path, config: dict) -> dict:
    """Return each person's reachable points for their most frequent destination."""
    base = _api_base(config)
    routing = config.get("routing") or {}
    zone = ZoneInfo(config.get("timezone") or "UTC")
    day = commute_date(config)
    people = []
    for person in config.get("people") or []:
        destination = max(person["destinations"], key=lambda d: d["days_per_week"])
        lat, lon = round(float(destination["lat"]), 4), round(float(destination["lon"]), 4)
        modes = person["modes"]
        mode = next(m for m in ("transit", "bike", "drive", "walk") if m in modes)
        cap = person.get("max_minutes")
        # A little past the cap, so the map can follow a cap slider without another request.
        limit = min(120, math.ceil((cap or 45) + 15))
        clock = (destination.get("arrive_by") or destination.get("outbound_time")
                 or routing.get("arrive_by") or routing.get("outbound_time") or "08:00")
        local = datetime.fromisoformat(f"{day}T{clock}:00").replace(tzinfo=zone)
        arrive = local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = {
            "id": person["id"], "name": person.get("name") or person["id"], "cap": cap, "dest": [lat, lon],
            "mode": mode, "kind": "stops" if mode == "transit" else "grid", "spacing_m": None,
            "max_minutes": limit, "arrive_by": arrive, "stops": [],
        }
        key = hashlib.sha256(json.dumps([1, base, lat, lon, mode, limit, arrive if mode == "transit" else None]).encode()).hexdigest()
        path = Path(workspace) / "routing" / "reach" / f"{key}.json"
        with _lock:
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                row.update(stops=saved["stops"], spacing_m=saved["spacing_m"])
            except (OSError, ValueError, KeyError, TypeError):
                try:
                    if mode == "transit":
                        row["stops"] = _transit(base, lat, lon, arrive, limit)
                    else:
                        row["stops"], row["spacing_m"] = _grid(base, lat, lon, mode, limit)
                    _write(path, {"stops": row["stops"], "spacing_m": row["spacing_m"]})
                except RuntimeError as exc:
                    row["error"] = str(exc)
        people.append(row)
    return {"people": people}


__all__ = ["commute_date", "has_timetable", "reach", "thin"]
