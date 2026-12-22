"""Compare Goldblum's batched commute times with full /plan itineraries.

    uv run python scripts/bench_commutes.py --cache /tmp/goldblum-bench
    uv run python scripts/bench_commutes.py --cache /tmp/goldblum-bench --homes 300 --city chicago

Homes are random points, not listings. Each city times two directions for one
workplace; ``--homes 300`` adds the full 300 homes x 3 people run. Every answer
is kept in --cache, so a second run costs no requests. A cold run asks the
volunteer-run Transitous service for about 75 (Chicago), 55 (London) or, with
--homes 300 --city chicago, 160 requests: do not loop it.

    uv run python scripts/bench_commutes.py --cache /tmp/fresh --city chicago --seed 5 --points 20 --max-requests 50

checks 20 points nobody has tuned anything on. --points also skips the comparison with 0.6.1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib import parse, request
from zoneinfo import ZoneInfo

from housing import matrix, routing

CITIES = {
    # workplaces (landmarks), latitudes, longitudes, timezone, homes checked against /plan
    "chicago": (((41.8837, -87.6325), (41.7906, -87.5831), (41.9236, -87.6355)),
                (41.80, 41.99), (-87.75, -87.63), "America/Chicago", 25),
    "london": (((51.5155, -0.0922), (51.4967, -0.1764), (51.5246, -0.1340)),
               (51.45, 51.58), (-0.24, 0.03), "Europe/London", 15),
}
ARRIVE, LEAVE, OLD_DEPART = "09:00", "17:30", "08:00"
WINDOW = 20


def homes_for(city, count, seed=11):
    _, lats, lons, _, _ = CITIES[city]
    rng = random.Random(seed)
    return [(round(rng.uniform(*lats), 4), round(rng.uniform(*lons), 4)) for _ in range(count)]


def plan(cache, **query):
    """One cached /plan request, with the seconds it took when it was made."""

    url = matrix.TRANSITOUS_URL + "?" + parse.urlencode(query, safe=",;:")
    path = cache / (hashlib.sha256((url + "null").encode()).hexdigest()[:20] + ".json")
    if not path.is_file():
        if plan.requests >= plan.limit:
            raise BudgetSpent
        time.sleep(0.5)
        started = time.monotonic()
        with request.urlopen(request.Request(url, headers={"User-Agent": matrix.USER_AGENT}), timeout=60) as response:
            data = json.loads(response.read())
        path.write_text(json.dumps({"s": round(time.monotonic() - started, 2), "d": data}))
        plan.requests += 1
    saved = json.loads(path.read_text())
    return saved["d"], saved["s"]


class BudgetSpent(Exception):
    pass


plan.requests, plan.limit = 0, 10_000


def at(day, clock, tz):
    return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=ZoneInfo(tz))


def utc(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def reference(cache, home, work, moment, outbound):
    """Exact typical and bad-day minutes from every itinerary in the window."""

    text = [f"{lat},{lon}" for lat, lon in ((home, work) if outbound else (work, home))]
    data, seconds = plan(
        cache, fromPlace=text[0], toPlace=text[1], time=utc(moment), arriveBy="true" if outbound else "false",
        numItineraries=5, searchWindow=2700, maxPreTransitTime=1800, maxPostTransitTime=1800,
        directModes="WALK", transitModes="TRANSIT", detailedTransfers="false",
    )
    trips = [tuple(datetime.fromisoformat(trip[key].replace("Z", "+00:00")) for key in ("startTime", "endTime"))
             for trip in data.get("itineraries") or []]
    typical, bad_day = matrix.summarize_timetable(trips, moment, arrive_by=outbound, window=WINDOW)
    walk = min((trip["duration"] / 60 for trip in data.get("direct") or []), default=None)
    known = [value for value in (typical, walk) if value is not None]
    return min(known, default=None), min((v for v in (bad_day, walk) if v is not None), default=None), seconds


def old_method(cache, home, work, moment):
    """What Goldblum 0.6.1 sent for every home, person, mode and direction."""

    data, seconds = plan(
        cache, fromPlace=f"{home[0]},{home[1]}", toPlace=f"{work[0]},{work[1]}", time=utc(moment),
        numItineraries=3, maxTravelTime=120, directModes="WALK", transitModes="TRANSIT",
    )
    found = [trip["duration"] / 60 for key in ("itineraries", "direct") for trip in data.get(key) or []]
    return min(found, default=None), seconds


def new_method(cache, city, homes, day, people, **clocks):
    works, _, _, tz, _ = CITIES[city]
    config = {
        "timezone": tz,
        "routing": {"engine": "transitous", "date": day, "return_time": LEAVE, **clocks},
        "people": [
            {"id": f"person{index}", "modes": modes, "destinations": [
                {"id": "work", "lat": works[index][0], "lon": works[index][1]}]}
            for index, modes in enumerate(people)
        ],
    }
    listings = [{"id": str(index), "lat": lat, "lon": lon} for index, (lat, lon) in enumerate(homes)]
    return routing.compute_routes(listings, config, cache / "goldblum")


def describe(label, pairs):
    both = [(ours, true) for ours, true in pairs if ours is not None and true is not None]
    errors = [ours - true for ours, true in both]
    differ = sum((ours is None) != (true is None) for ours, true in pairs)
    if errors:
        print(f"  {label:<34} n={len(both):<3} mean error {statistics.mean(map(abs, errors)):4.1f} min   "
              f"worst {max(map(abs, errors)):4.1f}   over 3 min: {sum(abs(e) > 3 for e in errors)}   bias {statistics.mean(errors):+.1f}   found by only one side: {differ}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--city", choices=[*CITIES, "all"], default="all")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--homes", type=int, default=0, help="also time this many homes x 3 people")
    parser.add_argument("--date", default=None)
    parser.add_argument("--seed", type=int, default=11, help="which random points; the waiting correction was chosen on 11")
    parser.add_argument("--points", type=int, default=0, help="check this many points against /plan and nothing else")
    parser.add_argument("--max-requests", type=int, default=0, help="stop once this many requests have been sent")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    seconds, batch_requests = [], 0
    for city in CITIES if args.city == "all" else [args.city]:
        works, _, _, tz, checked = CITIES[city]
        day = args.date or routing._next_tuesday(tz)
        everyone = [["walk", "transit"], ["walk", "transit"], ["walk", "bike", "transit"]]
        checked = args.points or checked
        homes = homes_for(city, max(checked, args.homes), args.seed)
        started = time.monotonic()
        payload = new_method(args.cache, city, homes, day, everyone if args.homes else everyone[:1], arrive_by=ARRIVE)
        elapsed = time.monotonic() - started
        meta = payload["engine"]["metadata"]
        batch_requests += 0 if payload["cache"]["hit"] else meta["requests_made"]
        print(f"{city}, {day}: {len(homes)} homes x {len(everyone) if args.homes else 1} people")
        if not payload["cache"]["hit"]:
            print(f"  measured now: {elapsed:.0f} s, {meta['requests_made']} requests; warnings: {payload['warnings']}")
        else:
            print(f"  from cache; when first run: {meta['seconds']} s, {meta['requests_made']} requests")
        rows = {(row["listing_id"], row["mode"]): row for row in payload["results"] if row["person_id"] == "person0"}
        if args.max_requests:
            plan.limit = max(0, args.max_requests - batch_requests)
        typical, bad, bias = [], [], {"outbound": [], "return": []}
        try:
            for index, home in enumerate(homes[:checked]):
                row = rows[(str(index), "transit")]
                for outbound, name, clock in ((True, "outbound", ARRIVE), (False, "return", LEAVE)):
                    true, true_bad, took = reference(args.cache, home, works[0], at(day, clock, tz), outbound)
                    seconds.append(took)
                    typical.append((row[f"{name}_minutes"], true))
                    bad.append((row[f"{name}_bad_day_minutes"], true_bad))
                    bias[name].append(typical[-1])
        except BudgetSpent:
            print(f"  stopped at {args.max_requests} requests")
        describe("typical trip vs /plan", typical)
        for name, pairs in bias.items():
            describe(f"  {name} only", pairs)
        describe("bad day vs /plan", bad)
        if args.points:
            (args.cache / f"pairs-{city}-{args.seed}.json").write_text(json.dumps({"homes": homes[:checked], "typical": typical, "bad_day": bad}))
            continue
        # The previous method, and the new one asked the same "leave at 8:00" question.
        sample = homes[:10]
        depart = new_method(args.cache, city, sample, day, everyone[:1], outbound_time=OLD_DEPART)
        batch_requests += 0 if depart["cache"]["hit"] else depart["engine"]["metadata"]["requests_made"]
        rows = [row for row in depart["results"] if row["mode"] == "transit"]
        previous = [old_method(args.cache, home, works[0], at(day, OLD_DEPART, tz)) for home in sample]
        describe(f"leave at {OLD_DEPART} vs 0.6.1's answer", [(row["outbound_minutes"], old[0]) for row, old in zip(rows, previous)])
        old_seconds = statistics.mean(old[1] for old in previous)
        if args.homes:
            pairs = len(homes) * len(everyone) * 2
            print(f"  0.6.1, transit alone: {pairs} requests x {old_seconds:.1f} s = about {pairs * (old_seconds + .15) / 60:.0f} min")
    print(f"requests made by this run: {plan.requests + batch_requests}")


if __name__ == "__main__":
    main()
