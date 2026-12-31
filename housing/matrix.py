"""Batch commute times from a MOTIS server (public Transitous or your own).

One request times up to 128 homes against one workplace, so a whole search
costs dozens of requests instead of thousands. Transit legs are sampled at
several clock times: ``typical`` is the median door-to-door trip and
``bad_day`` is the longest sample with its waiting time left in.

Before timing a long list, three requests per workplace and direction list
every stop in reach, and homes clearly past the longest limit stop there with
a rough figure. Only the rest are timed exactly.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib import error as urlerror, parse as urlparse, request as urlrequest

from . import __version__
from .reach import FEW_STOPS, thin

TRANSITOUS_URL = "https://api.transitous.org/api/v1/plan"
# Transitous asks every client for a name, a version and a way to reach it.
USER_AGENT = f"goldblum/{__version__} (+https://github.com/riddlejack/Goldblum)"
# serverConfig.maxOneToManySize on Transitous, and the MOTIS default.
MAX_MANY = 128
# Transitous asks to be contacted above 720 requests in 24 hours.
PUBLIC_DAILY_LIMIT = 700
# The batch endpoint rounds each walk up to whole minutes; /plan does not.
# Measured on 380 Chicago and London samples: 1.2 minutes on average.
BATCH_ROUNDING_MINUTES = 1.0
# A typical one-way commute, used only to turn a departure into a deadline.
DEPARTURE_TO_ARRIVAL = timedelta(minutes=40)
REVISION = 1

# A home this far past the longest limit by the rough figure is not timed exactly.
ROUGH_MARGIN = 10
# The longest trip the rough look asks for. Past it, a home is only known to be further than this.
ROUGH_REACH = 90
ROUGH_CLOCKS, ROUGH_CLOCK_STEP = 3, 10
# Straight-line walking pace and the minute a stop adds, fitted in web/reach.js against door-to-door answers.
ROUGH_WALK_M_PER_MIN = 54
# Straight-line metres a minute: faster than any trip can be, and a usual one with its detours.
STREET_PACE = {"walk": (80, 54), "bike": (300, 192), "drive": (1800, 640)}
METRES_PER_DEGREE = 111_320

INTERMODAL_PATHS = ("/api/experimental/one-to-many-intermodal", "/api/v1/one-to-many-intermodal")
REACH_PATH = "/api/v1/one-to-all"
STREET_PATH = "/api/v1/one-to-many"
STREET_MODES = {"walk": "WALK", "bike": "BIKE", "drive": "CAR"}

Point = tuple[float, float]
_sleep = time.sleep


class MatrixError(RuntimeError):
    """A request that did not produce a usable answer."""


class MissingEndpoint(MatrixError):
    """The server does not offer this endpoint."""


def _utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _minutes(entry: Any) -> float | None:
    value = entry.get("duration") if isinstance(entry, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1e6:
        return None
    return value / 60.0


def _smaller(*values: float | None) -> float | None:
    known = [value for value in values if value is not None]
    return min(known) if known else None


def _metres(a: Point, b: Point) -> float:
    return math.hypot((a[0] - b[0]), (a[1] - b[1]) * math.cos(math.radians((a[0] + b[0]) / 2))) * METRES_PER_DEGREE


def rough_minutes(one: Point, homes: list[Point], stops: list[list], max_walk: int) -> dict[Point, float]:
    """Minutes from each home by the best stop within ``max_walk`` minutes on foot. Homes near no stop are absent."""

    reach = max_walk * ROUGH_WALK_M_PER_MIN
    tall = reach / METRES_PER_DEGREE
    wide = tall / max(0.05, math.cos(math.radians(abs(one[0]) + 1)))  # A degree further from the equator covers the city.
    cells: dict[tuple[int, int], list] = {}
    for stop in stops:
        cells.setdefault((math.floor(stop[0] / tall), math.floor(stop[1] / wide)), []).append(stop)
    found = {}
    for home in homes:
        row, column = math.floor(home[0] / tall), math.floor(home[1] / wide)
        best = math.inf
        for near in ((row + i, column + j) for i in (-1, 0, 1) for j in (-1, 0, 1)):
            for lat, lon, minutes in cells.get(near, ()):
                if minutes < best and (away := _metres(home, (lat, lon))) <= reach:
                    best = min(best, minutes + away / ROUGH_WALK_M_PER_MIN + 1)
        if best < math.inf:
            found[home] = best
    return found


def summarize_samples(samples: list[float | None], step: float) -> tuple[float | None, float | None]:
    """Return (typical trip, bad day) from evenly spaced waits-included samples.

    A batch duration runs from the requested clock time, so it includes the
    slack before a deadline or the wait for a departure. Moving the clock by
    ``step`` and seeing the duration move equally means it is the same trip;
    the shortest of those is that trip with less than ``step`` of slack left,
    so half a step is the best estimate of what remains.
    """

    found = [(index, value) for index, value in enumerate(samples) if value is not None]
    if not found or len(found) * 2 <= len(samples):
        return None, None
    trips: dict[int, float] = {}
    keys = [round(value + index * step) for index, value in found]
    for key, (_, value) in zip(keys, found):
        trips[key] = min(value, trips.get(key, value))
    slack = step / 2 if len(samples) > 1 else 0.0
    typical = statistics.median(trips[key] for key in keys) - slack - BATCH_ROUNDING_MINUTES
    bad_day = max(value for _, value in found) - BATCH_ROUNDING_MINUTES
    return max(1.0, typical), max(1.0, bad_day)


def summarize_timetable(
    trips: list[tuple[datetime, datetime]], moment: datetime, *, arrive_by: bool, window: int
) -> tuple[float | None, float | None]:
    """The same two figures from an exact list of (leave, arrive) trips."""

    lengths, waits = [], []
    for offset in range(window + 1):
        if arrive_by:
            clock = moment - timedelta(minutes=offset)
            usable = [trip for trip in trips if trip[1] <= clock]
            best = max(usable, key=lambda trip: (trip[0], -trip[1].timestamp()), default=None)
        else:
            clock = moment + timedelta(minutes=offset)
            usable = [trip for trip in trips if trip[0] >= clock]
            best = min(usable, key=lambda trip: (trip[1], -trip[0].timestamp()), default=None)
        if best is not None:
            lengths.append((best[1] - best[0]).total_seconds() / 60)
            waits.append(abs((clock - (best[0] if arrive_by else best[1])).total_seconds()) / 60)
    if len(lengths) * 2 <= window + 1:
        return None, None
    return statistics.median(lengths), max(waits)


class CommuteMatrix:
    """Times one place against many homes, with a private per-home disk cache."""

    def __init__(
        self,
        plan_url: str,
        cache_dir: Path | None,
        *,
        usage_dir: Path,
        max_trip_minutes: int = 120,
        max_walk_minutes: int = 30,
        samples: int = 5,
        step_minutes: int = 5,
    ) -> None:
        self.base = plan_url.split("/api/")[0].rstrip("/")
        self.public = urlparse.urlsplit(plan_url).hostname == "api.transitous.org"
        self.cache_dir = cache_dir
        self.usage_path = usage_dir / "usage.json"
        self.max_trip = max_trip_minutes
        self.max_walk = max_walk_minutes
        self.samples = samples
        self.step = step_minutes
        self.requests_made = 0
        self.cache_hits = 0
        self.rough_homes = 0
        self.used_plan_fallback = False
        self.errors: list[str] = []
        self._requests_today = self._read_usage()
        self._missing: set[str] = set()
        self._give_up = False
        self._next_start = 0.0
        self._lock = threading.Lock()

    # Requests -------------------------------------------------------------

    def _read_usage(self) -> int:
        """Requests in the last 24 hours. Counting by calendar day would allow twice the limit around midnight."""
        self._hours: dict[str, int] = {}
        try:
            saved = json.loads(self.usage_path.read_text(encoding="utf-8"))
            oldest = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H")
            hours = saved["hours"] if "hours" in saved else {f"{saved['date']}T23": saved["requests"]}  # how versions up to 0.8 kept it
            self._hours = {hour: int(count) for hour, count in hours.items() if hour >= oldest}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return sum(self._hours.values())

    def _take_turn(self) -> None:
        with self._lock:
            if self.public and self._requests_today >= PUBLIC_DAILY_LIMIT:
                self._give_up = True
                raise MatrixError(
                    f"reached today's limit of {PUBLIC_DAILY_LIMIT} requests to the volunteer-run "
                    "Transitous service; finished homes are saved, so run it again tomorrow"
                )
            if self._give_up:
                raise MatrixError("stopped after earlier failures")
            self.requests_made += 1
            self._requests_today += 1
            hour = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H")
            self._hours[hour] = self._hours.get(hour, 0) + 1
            now = time.monotonic()
            start = max(now, self._next_start)
            self._next_start = start + (0.25 if self.public else 0.0)
        if start > now:
            _sleep(start - now)

    def _fetch(self, path: str, *, body: dict | None = None, query: dict | None = None) -> Any:
        url = self.base + path + (f"?{urlparse.urlencode(query)}" if query else "")
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        request = urlrequest.Request(url, data=data, headers=headers)
        for attempt in range(3):
            self._take_turn()
            try:
                with urlrequest.urlopen(request, timeout=60) as response:
                    return json.loads(response.read(16 * 1024 * 1024))
            except urlerror.HTTPError as exc:
                if exc.code in (404, 405, 501):
                    raise MissingEndpoint(f"{path} is not available") from exc
                problem, retry = f"HTTP {exc.code}", exc.code == 429 or exc.code >= 500
                wait = exc.headers.get("Retry-After", "") if exc.headers else ""
                delay = min(30.0, float(wait)) if wait.isdigit() else 1.0 + 2.0 * attempt
            except (OSError, ValueError) as exc:
                problem, retry, delay = str(getattr(exc, "reason", exc)), True, 1.0 + 2.0 * attempt
            if not retry:
                break
            if attempt < 2:
                _sleep(delay)
        if retry:
            # The service is down or refusing us: do not keep knocking.
            with self._lock:
                self._give_up = True
        raise MatrixError(f"{urlparse.urlsplit(self.base).netloc} did not answer ({problem})")

    # One chunk of homes ----------------------------------------------------

    def _clocks(self, moment: datetime, *, to_one: bool, arrive_by: bool) -> list[datetime]:
        """Clock times to sample: up to a deadline, or onward from a departure.

        Many-to-one batches only accept a deadline, so "leave home at 8:00" is
        sampled as arriving in the period ``DEPARTURE_TO_ARRIVAL`` later.
        """

        span = timedelta(minutes=self.step * (self.samples - 1))
        if to_one and not arrive_by:
            moment += DEPARTURE_TO_ARRIVAL + span / 2
        step = timedelta(minutes=-self.step if to_one else self.step)
        return [moment + step * index for index in range(self.samples)]

    def _intermodal(self, one: Point, many: list[Point], moment: datetime, *, to_one: bool) -> tuple[list, list]:
        body = {
            "one": f"{one[0]},{one[1]}",
            "many": [f"{lat},{lon}" for lat, lon in many],
            "time": _utc(moment),
            "arriveBy": to_one,
            "maxTravelTime": self.max_trip,
            "maxPreTransitTime": self.max_walk * 60,
            "maxPostTransitTime": self.max_walk * 60,
            "maxDirectTime": self.max_trip * 60,
        }
        for path in INTERMODAL_PATHS:
            if path in self._missing:
                continue
            try:
                data = self._fetch(path, body=body)
            except MissingEndpoint:
                self._missing.add(path)
                continue
            streets = data.get("street_durations") if isinstance(data, dict) else None
            transit = data.get("transit_durations") if isinstance(data, dict) else None
            if not isinstance(streets, list) or not isinstance(transit, list) or not len(streets) == len(transit) == len(many):
                raise MatrixError("the routing server returned an unexpected answer")
            return (
                [_minutes(entry) for entry in streets],
                [_smaller(*(_minutes(entry) for entry in options or [])) for options in transit],
            )
        raise MissingEndpoint("no batch transit endpoint")

    def _street(self, mode: str, one: Point, many: list[Point], *, to_one: bool) -> list[float | None]:
        if STREET_PATH in self._missing:
            raise MissingEndpoint(STREET_PATH)
        try:
            data = self._fetch(STREET_PATH, body={
                "one": f"{one[0]};{one[1]}",
                "many": [f"{lat};{lon}" for lat, lon in many],
                "mode": STREET_MODES[mode],
                "max": self.max_trip * 60,
                "maxMatchingDistance": 250,
                "arriveBy": to_one,
            })
        except MissingEndpoint:
            self._missing.add(STREET_PATH)
            raise
        if not isinstance(data, list) or len(data) != len(many):
            raise MatrixError("the routing server returned an unexpected answer")
        return [_minutes(entry) for entry in data]

    def _plan(self, mode: str, start: Point, end: Point, moment: datetime, *, arrive_by: bool) -> dict[str, Any]:
        """Per-home fallback for servers without the batch endpoints."""

        window = self.step * (self.samples - 1)
        query = {
            "fromPlace": f"{start[0]},{start[1]}",
            "toPlace": f"{end[0]},{end[1]}",
            "time": _utc(moment),
            "arriveBy": "true" if arrive_by else "false",
            "maxTravelTime": self.max_trip,
            "maxDirectTime": self.max_trip * 60,
            "directModes": STREET_MODES.get(mode, "WALK"),
            "transitModes": "TRANSIT" if mode == "transit" else "",
        }
        if mode == "transit":
            query.update(
                searchWindow=(window + 25) * 60,
                maxPreTransitTime=self.max_walk * 60,
                maxPostTransitTime=self.max_walk * 60,
            )
        data = self._fetch("/api/v1/plan", query=query)
        if not isinstance(data, dict):
            raise MatrixError("the routing server returned an unexpected answer")
        direct = _smaller(*(_minutes(item) for item in data.get("direct") or []))
        if mode != "transit":
            return {mode: direct}
        trips = []
        for item in data.get("itineraries") or []:
            try:
                trips.append(tuple(
                    datetime.fromisoformat(item[key].replace("Z", "+00:00")) for key in ("startTime", "endTime")
                ))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        typical, bad_day = summarize_timetable(trips, moment, arrive_by=arrive_by, window=window)
        return {"walk": direct, "transit": typical, "bad_day": bad_day}

    # A first look: which homes are clearly too far ------------------------

    def _stops(self, one: Point, clock: datetime, *, to_one: bool) -> list[list]:
        """Every stop within ``ROUGH_REACH`` minutes, saved so a later search asks nothing."""

        spec = [REVISION, self.base, "stops", one, to_one, _utc(clock), ROUGH_REACH, self.max_walk]
        path = self.cache_dir / f"stops-{hashlib.sha256(json.dumps(spec).encode()).hexdigest()}.json" if self.cache_dir else None
        if path is not None and path.is_file():
            try:
                return json.loads(path.read_text(encoding="utf-8"))["stops"]
            except (OSError, ValueError, KeyError, TypeError):
                pass
        data = self._fetch(REACH_PATH, query={
            "one": f"{one[0]},{one[1]}", "time": _utc(clock), "arriveBy": "true" if to_one else "false",
            "maxTravelTime": ROUGH_REACH, "maxPreTransitTime": self.max_walk * 60, "maxPostTransitTime": self.max_walk * 60,
        })
        rows = data.get("all") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise MatrixError("the routing server returned an unexpected answer")
        points = []
        for row in rows:
            place = row.get("place") or {}
            values = (place.get("lat"), place.get("lon"), row.get("duration"))
            if all(isinstance(value, (int, float)) and math.isfinite(value) for value in values):
                points.append((values[0], values[1], math.ceil(values[2])))
        stops = thin(points)
        if path is not None:
            _write_private(path, {"stops": stops})
        return stops

    def _too_far(self, mode: str, one: Point, homes: list[Point], moment: datetime, enough: float, *, to_one: bool, arrive_by: bool,
                 exact: set[Point] | None = None) -> dict[Point, dict[str, Any]]:
        """Rough figures for the homes that cannot be within ``enough`` minutes, give or take ``ROUGH_MARGIN``.

        With ``exact``, every home outside that set gets its rough figure too, however near it is.

        Transit takes the best of three clock times ten minutes apart, since an early arrival counts as travelling.
        """

        limit = enough + ROUGH_MARGIN
        spare = set() if exact is None else set(homes) - exact
        if mode != "transit":
            fastest, usual = STREET_PACE[mode]
            away = {home: _metres(home, one) for home in homes}
            return {home: {mode: far / usual, "rough": True} for home, far in away.items() if home in spare or far / fastest > limit}
        if limit >= ROUGH_REACH:
            return {}
        first = self._clocks(moment, to_one=to_one, arrive_by=arrive_by)[0]
        step = timedelta(minutes=-ROUGH_CLOCK_STEP if to_one else ROUGH_CLOCK_STEP)
        best: dict[Point, float] = {}
        try:
            for index in range(ROUGH_CLOCKS):
                stops = self._stops(one, first + step * index, to_one=to_one)
                if sum(minutes <= 30 for _, _, minutes in stops) <= FEW_STOPS:
                    return {}  # No local timetable here, so silence about a home says nothing.
                for home, minutes in rough_minutes(one, homes, stops, self.max_walk).items():
                    best[home] = min(minutes, best.get(home, math.inf))
        except MatrixError:
            return {}  # Time every home exactly instead.
        found = {}
        for home in homes:
            walk, transit = _metres(home, one) / ROUGH_WALK_M_PER_MIN, min(best.get(home, math.inf), ROUGH_REACH)
            if home in spare or min(walk, transit) > limit:
                found[home] = {"walk": walk, "transit": transit, "bad_day": None, "rough": True}
        return found

    # One leg: one workplace, one direction, every home ---------------------

    def leg(
        self, mode: str, one: Point, many: list[Point], moment: datetime, *, to_one: bool,
        arrive_by: bool = False, enough: float | None = None, exact: set[Point] | None = None, progress: Callable[[float], None] | None = None,
    ) -> dict[Point, dict[str, Any]]:
        """Return minutes per home; homes whose request failed are absent.

        ``enough`` is the longest trip anyone would accept. Homes clearly past it
        carry ``rough`` figures that are never saved as exact ones. ``exact``
        names the only homes worth an exact time; None means all of them.

        ``mode="transit"`` also yields ``walk`` from the same requests.
        ``to_one`` is home to workplace; ``arrive_by`` makes ``moment`` the
        deadline there instead of the time of leaving home.
        """

        spec = [REVISION, self.base, mode, one, to_one, self.max_trip]
        if mode == "transit":
            spec += [_utc(moment), arrive_by, self.max_walk, self.samples, self.step]
        key = hashlib.sha256(json.dumps(spec).encode()).hexdigest()
        path = self.cache_dir / f"leg-{key}.json" if self.cache_dir else None
        saved: dict[str, dict[str, Any]] = {}
        if path is not None and path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))["homes"]
                saved = loaded if isinstance(loaded, dict) else {}
            except (OSError, ValueError, KeyError, TypeError):
                saved = {}
        names = {point: f"{point[0]},{point[1]}" for point in dict.fromkeys(many)}
        results = {point: saved[name] for point, name in names.items() if name in saved}
        self.cache_hits += len(results)
        pending = [point for point in names if point not in results]
        if enough is not None and len(pending) > MAX_MANY:
            far = self._too_far(mode, one, pending, moment, enough, to_one=to_one, arrive_by=arrive_by, exact=exact)
            self.rough_homes += len(far)
            results.update(far)
            pending = [point for point in pending if point not in far]
        for found in self._compute(mode, one, pending, moment, to_one=to_one, arrive_by=arrive_by):
            results.update(found)
            if path is not None and found:
                saved.update({names[point]: value for point, value in found.items()})
                _write_private(path, {"homes": saved})
            if progress:
                progress(len(results) / len(names))
        if self.requests_made:
            _write_private(self.usage_path, {"hours": self._hours, "requests": self._requests_today})
        if progress:
            progress(1.0)
        return results

    def _compute(self, mode, one, pending, moment, *, to_one, arrive_by):
        """Yield finished homes chunk by chunk, so an interruption keeps them."""

        if not pending:
            return
        chunks = [pending[index:index + MAX_MANY] for index in range(0, len(pending), MAX_MANY)]
        clocks = self._clocks(moment, to_one=to_one, arrive_by=arrive_by) if mode == "transit" else [moment]
        with ThreadPoolExecutor(max_workers=2 if self.public else 4) as pool:
            def ask(chunk, clock):
                if mode == "transit":
                    return self._intermodal(one, chunk, clock, to_one=to_one)
                return self._street(mode, one, chunk, to_one=to_one)

            # The first answer shows whether the server has the batch endpoint.
            first = pool.submit(ask, chunks[0], clocks[0])
            try:
                first.result()
            except MissingEndpoint:
                yield from self._compute_by_plan(pool, mode, one, pending, moment, to_one=to_one, arrive_by=arrive_by)
                return
            except MatrixError as exc:
                self._note(exc)
            jobs = [
                [first if chunk is chunks[0] and clock is clocks[0] else pool.submit(ask, chunk, clock) for clock in clocks]
                for chunk in chunks
            ]
            for chunk, futures in zip(chunks, jobs):
                try:
                    answers = [future.result() for future in futures]
                except MatrixError as exc:
                    self._note(exc)
                    continue
                if mode != "transit":
                    yield {point: {mode: answers[0][index]} for index, point in enumerate(chunk)}
                    continue
                found = {}
                for index, point in enumerate(chunk):
                    typical, bad_day = summarize_samples([answer[1][index] for answer in answers], self.step)
                    found[point] = {"walk": answers[0][0][index], "transit": typical, "bad_day": bad_day}
                yield found

    def _compute_by_plan(self, pool, mode, one, pending, moment, *, to_one, arrive_by):
        self.used_plan_fallback = True

        def ask(point):
            start, end = (point, one) if to_one else (one, point)
            return self._plan(mode, start, end, moment, arrive_by=arrive_by)

        for index in range(0, len(pending), 20):
            group = pending[index:index + 20]
            found = {}
            for point, future in [(point, pool.submit(ask, point)) for point in group]:
                try:
                    found[point] = future.result()
                except MatrixError as exc:
                    self._note(exc)
            yield found

    def _note(self, exc: Exception) -> None:
        message = str(exc)
        if message not in self.errors and not (self.errors and message.startswith("stopped after")):
            self.errors.append(message)


def _write_private(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
    if os.name == "posix":
        temporary.chmod(0o600)
    temporary.replace(path)
