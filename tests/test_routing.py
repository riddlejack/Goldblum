from __future__ import annotations

import csv
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlsplit

import pytest

from housing import matrix, routing


def _write_gtfs(path: Path, start: str = "20260701", end: str = "20260731") -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "calendar.txt",
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
            f"weekday,1,1,1,1,1,0,0,{start},{end}\n",
        )


def _config(network_dir: Path) -> dict:
    return {
        "timezone": "America/Chicago",
        "routing": {
            "engine": "r5r",
            "network_dir": str(network_dir),
            "date": "2026-07-21",
            "outbound_time": "08:15",
            "return_time": "17:45",
            "time_window_minutes": 5,
            "threads": 1,
            "max_memory_gb": 2,
            "cache": False,
        },
        "people": [
            {
                "id": "p1",
                "name": "One",
                "modes": ["walk", "transit"],
                "max_minutes": 35,
                "destinations": [
                    {
                        "id": "library",
                        "name": "Library",
                        "lat": 41.88,
                        "lon": -87.63,
                        "days_per_week": 3,
                    }
                ],
            },
            {
                "id": "p2",
                "name": "Two",
                "modes": ["bike"],
                "max_minutes": 20,
                "destinations": [
                    {
                        "id": "park",
                        "name": "Park",
                        "lat": 41.91,
                        "lon": -87.64,
                        "days_per_week": 2,
                        "outbound_time": "09:00",
                        "return_time": "18:30",
                    }
                ],
            },
        ],
    }


def _fake_engine(*, origins, destinations, jobs, **kwargs):
    rows = []
    for job in jobs:
        destination_ids = job["destination_keys"].split(";")
        if job["direction"] == "outbound":
            pairs = ((origin["id"], destination_id) for origin in origins for destination_id in destination_ids)
        else:
            pairs = ((destination_id, origin["id"]) for destination_id in destination_ids for origin in origins)
        base = {"walk": 28, "transit": 19, "bike": 14, "drive": 8}[job["mode"]]
        direction_add = 0 if job["direction"] == "outbound" else 4
        for from_id, to_id in pairs:
            rows.append(
                {
                    "job_id": job["job_id"],
                    "direction": job["direction"],
                    "mode": job["mode"],
                    "from_id": from_id,
                    "to_id": to_id,
                    "minutes": str(base + direction_add),
                }
            )
    return rows, {"r5r_version": "test-engine"}


def test_added_origin_only_computes_new_coordinates(tmp_path, monkeypatch):
    network = tmp_path / "network"
    network.mkdir()
    _write_gtfs(network / "feed.zip")
    config = _config(network)
    config["routing"]["cache"] = True
    calls = []
    def engine(**kwargs):
        calls.append(len(kwargs["origins"]))
        return _fake_engine(**kwargs)
    monkeypatch.setattr(routing, "_execute_r5r", engine)
    listings = [{"id": "a", "lat": 41.89, "lon": -87.62}, {"id": "b", "lat": 41.89, "lon": -87.62}]
    first = routing.compute_routes(listings, config, tmp_path / "routes")
    listings.append({"id": "c", "lat": 41.90, "lon": -87.65})
    second = routing.compute_routes(listings, config, tmp_path / "routes")
    assert calls == [1, 1]
    assert {r["listing_id"] for r in second["results"]} == {"a", "b", "c"}
    assert second["engine"]["metadata"]["origins_reused"] == 1
    assert len(first["results"]) == 6


def test_compute_respects_person_modes_direction_times_and_weights(tmp_path, monkeypatch):
    network = tmp_path / "network"
    network.mkdir()
    _write_gtfs(network / "public-transit.zip")
    config = _config(network)
    monkeypatch.setattr(routing, "_execute_r5r", _fake_engine)

    payload = routing.compute_routes(
        [{"id": "home", "lat": 41.89, "lon": -87.62}], config, tmp_path / "routes"
    )

    assert payload["status"] == "success"
    keyed = {
        (row["person_id"], row["destination_id"], row["mode"]): row
        for row in payload["results"]
    }
    assert set(keyed) == {
        ("p1", "library", "walk"),
        ("p1", "library", "transit"),
        ("p2", "park", "bike"),
    }
    transit = keyed[("p1", "library", "transit")]
    assert transit["outbound_time"] == "08:15"
    assert transit["return_time"] == "17:45"
    assert transit["outbound_minutes"] == 19
    assert transit["return_minutes"] == 23
    assert transit["weekly_minutes"] == 126
    bike = keyed[("p2", "park", "bike")]
    assert (bike["outbound_time"], bike["return_time"]) == ("09:00", "18:30")
    assert bike["capped"] is False


def test_drive_requires_opt_in_then_adds_parking_per_leg(tmp_path, monkeypatch):
    network = tmp_path / "network"
    network.mkdir()
    config = _config(network)
    config["people"] = [
        {
            "id": "driver",
            "modes": ["drive"],
            "max_minutes": 10,
            "destinations": [
                {"id": "civic", "lat": 41.9, "lon": -87.65, "days_per_week": 1}
            ],
        }
    ]
    monkeypatch.setattr(routing, "_execute_r5r", _fake_engine)

    denied = routing.compute_routes(
        [{"id": "home", "lat": 41.89, "lon": -87.62}], config, tmp_path / "denied"
    )["results"][0]
    assert denied["roundtrip_valid"] is False
    assert denied["unavailable_reason"] == "drive_requires_explicit_opt_in"
    assert denied["outbound_minutes"] is None

    config["routing"]["drive_enabled"] = True
    config["routing"]["drive_parking_minutes"] = 3
    allowed = routing.compute_routes(
        [{"id": "home", "lat": 41.89, "lon": -87.62}], config, tmp_path / "allowed"
    )["results"][0]
    assert allowed["model"] == "free_flow_osm_plus_parking"
    assert (allowed["outbound_minutes"], allowed["return_minutes"]) == (11, 15)
    assert allowed["daily_minutes"] == 26
    assert allowed["capped"] is True


def test_rank_keeps_missing_null_and_never_builds_mixed_personal_vehicle_roundtrip():
    listings = [{"id": "a"}, {"id": "b"}]
    people = [
        {
            "id": "p",
            "modes": ["bike", "drive"],
            "max_minutes": 25,
            "destinations": [{"id": "work", "days_per_week": 4}],
        }
    ]
    payload = {
        "results": [
            {
                "listing_id": "a",
                "person_id": "p",
                "destination_id": "work",
                "mode": "bike",
                "outbound_minutes": 10,
                "return_minutes": None,
                "roundtrip_valid": False,
            },
            {
                "listing_id": "a",
                "person_id": "p",
                "destination_id": "work",
                "mode": "drive",
                "outbound_minutes": None,
                "return_minutes": 12,
                "roundtrip_valid": False,
            },
            {
                "listing_id": "b",
                "person_id": "p",
                "destination_id": "work",
                "mode": "bike",
                "outbound_minutes": 20,
                "return_minutes": 30,
                "roundtrip_valid": True,
            },
        ]
    }

    ranked = routing.rank_listings(listings, people, payload)

    assert [row["listing_id"] for row in ranked] == ["b", "a"]
    complete, missing = ranked
    assert complete["people"][0]["weekly_minutes"] == 200
    assert complete["people"][0]["daily_minutes"] == 50
    assert complete["people"][0]["worst_leg_minutes"] == 30
    assert complete["people"][0]["over_cap"] is True
    assert missing["complete"] is False
    assert missing["mean_weekly_minutes"] is None
    assert missing["people"][0]["daily_minutes"] is None
    assert missing["missing_routes"][0]["reason"] == "no_valid_roundtrip_with_allowed_modes"


def test_rank_weights_destinations_and_reports_mixed_best_mode():
    people = [
        {
            "id": "p",
            "modes": ["walk", "bike"],
            "max_minutes": 30,
            "destinations": [
                {"id": "one", "days_per_week": 1},
                {"id": "two", "days_per_week": 3},
            ],
        }
    ]
    payload = {
        "results": [
            {
                "listing_id": "x",
                "person_id": "p",
                "destination_id": "one",
                "mode": "walk",
                "outbound_minutes": 10,
                "return_minutes": 10,
                "roundtrip_valid": True,
            },
            {
                "listing_id": "x",
                "person_id": "p",
                "destination_id": "one",
                "mode": "bike",
                "outbound_minutes": 12,
                "return_minutes": 12,
                "roundtrip_valid": True,
            },
            {
                "listing_id": "x",
                "person_id": "p",
                "destination_id": "two",
                "mode": "walk",
                "outbound_minutes": 30,
                "return_minutes": 30,
                "roundtrip_valid": True,
            },
            {
                "listing_id": "x",
                "person_id": "p",
                "destination_id": "two",
                "mode": "bike",
                "outbound_minutes": 15,
                "return_minutes": 17,
                "roundtrip_valid": True,
            },
        ]
    }

    person = routing.rank_listings([{"id": "x"}], people, payload)[0]["people"][0]
    assert person["best_mode"] == "mixed"
    assert person["weekly_minutes"] == 116
    assert person["daily_minutes"] == 29
    assert person["over_cap"] is False


def test_rank_can_pair_walk_outbound_with_transit_return():
    people = [
        {
            "id": "p",
            "modes": ["walk", "transit"],
            "max_minutes": 20,
            "destinations": [{"id": "work", "days_per_week": 1}],
        }
    ]
    payload = {
        "results": [
            {
                "listing_id": "x",
                "person_id": "p",
                "destination_id": "work",
                "mode": "walk",
                "outbound_minutes": 12,
                "return_minutes": None,
                "roundtrip_valid": False,
            },
            {
                "listing_id": "x",
                "person_id": "p",
                "destination_id": "work",
                "mode": "transit",
                "outbound_minutes": None,
                "return_minutes": 15,
                "roundtrip_valid": False,
            },
        ]
    }

    person = routing.rank_listings([{"id": "x"}], people, payload)[0]["people"][0]
    destination = person["destinations"][0]
    assert person["complete"] is True
    assert destination["best_mode"] == "walk/transit"
    assert (destination["outbound_mode"], destination["return_mode"]) == ("walk", "transit")
    assert destination["daily_minutes"] == 27


def test_rank_prefers_cap_compliant_pair_before_faster_breach():
    people = [
        {
            "id": "p",
            "modes": ["walk", "transit", "bike"],
            "max_minutes": 20,
            "destinations": [{"id": "work", "days_per_week": 1}],
        }
    ]
    payload = {
        "results": [
            {
                "listing_id": "x",
                "person_id": "p",
                "destination_id": "work",
                "mode": "walk",
                "outbound_minutes": 25,
                "return_minutes": 25,
                "roundtrip_valid": True,
            },
            {
                "listing_id": "x",
                "person_id": "p",
                "destination_id": "work",
                "mode": "transit",
                "outbound_minutes": 18,
                "return_minutes": 18,
                "roundtrip_valid": True,
            },
            {
                "listing_id": "x",
                "person_id": "p",
                "destination_id": "work",
                "mode": "bike",
                "outbound_minutes": 9,
                "return_minutes": 22,
                "roundtrip_valid": True,
            },
        ]
    }

    destination = routing.rank_listings([{"id": "x"}], people, payload)[0]["people"][0]["destinations"][0]
    assert destination["best_mode"] == "transit"
    assert destination["daily_minutes"] == 36


def test_zero_weight_destination_does_not_create_missing_route_or_cap_breach():
    people = [
        {
            "id": "p",
            "modes": ["walk"],
            "max_minutes": 1,
            "destinations": [{"id": "unused", "days_per_week": 0}],
        }
    ]
    ranking = routing.rank_listings([{"id": "x"}], people, {"results": []})[0]
    assert ranking["complete"] is True
    assert ranking["missing_routes"] == []
    assert ranking["people"][0]["daily_minutes"] == 0
    assert ranking["people"][0]["weekly_minutes"] == 0
    assert ranking["people"][0]["over_cap"] is False
    assert ranking["people"][0]["destinations"][0]["ignored_zero_weight"] is True


def test_zero_weight_destination_does_not_make_active_best_mode_mixed():
    people = [
        {
            "id": "p",
            "modes": ["walk"],
            "max_minutes": 30,
            "destinations": [
                {"id": "active", "days_per_week": 1},
                {"id": "unused", "days_per_week": 0},
            ],
        }
    ]
    payload = {
        "results": [
            {
                "listing_id": "x",
                "person_id": "p",
                "destination_id": "active",
                "mode": "walk",
                "outbound_minutes": 10,
                "return_minutes": 10,
                "roundtrip_valid": True,
            }
        ]
    }
    person = routing.rank_listings([{"id": "x"}], people, payload)[0]["people"][0]
    assert person["best_mode"] == "walk"


def test_fingerprints_detect_geometry_and_destination_changes(tmp_path):
    network = tmp_path / "network"
    network.mkdir()
    config = _config(network)
    listings = [{"id": "home", "lat": 41.1, "lon": -87.1}]
    request = routing.request_fingerprint(listings, config)
    payload = {
        "schema_version": routing.SCHEMA_VERSION,
        "request_fingerprint": request,
    }
    assert routing.routes_match(listings, config, payload)

    moved = [{"id": "home", "lat": 41.2, "lon": -87.1}]
    assert not routing.routes_match(moved, config, payload)
    changed = json.loads(json.dumps(config))
    changed["people"][0]["destinations"][0]["return_time"] = "19:00"
    assert routing.config_fingerprint(changed) != routing.config_fingerprint(config)
    assert not routing.routes_match(listings, changed, payload)


def test_weight_and_cap_changes_reuse_geometry_cache_and_refresh_values(tmp_path, monkeypatch):
    network = tmp_path / "network"
    network.mkdir()
    config = _config(network)
    config["people"] = config["people"][:1]
    config["people"][0]["modes"] = ["walk"]
    config["routing"]["cache"] = True
    listings = [{"id": "home", "lat": 41.89, "lon": -87.62}]
    monkeypatch.setattr(routing, "_execute_r5r", _fake_engine)
    first = routing.compute_routes(listings, config, tmp_path / "routes")
    assert first["results"][0]["weekly_minutes"] == 180
    physical_fingerprint = first["request_fingerprint"]

    config["people"][0]["max_minutes"] = 20
    config["people"][0]["destinations"][0]["days_per_week"] = 1

    def should_not_run(**kwargs):
        raise AssertionError("preference-only edit reran the routing engine")

    monkeypatch.setattr(routing, "_execute_r5r", should_not_run)
    second = routing.compute_routes(listings, config, tmp_path / "routes")
    assert second["cache"]["hit"] is True
    assert second["request_fingerprint"] == physical_fingerprint
    assert second["results"][0]["weekly_minutes"] == 60
    assert second["results"][0]["max_minutes"] == 20
    assert second["results"][0]["capped"] is True
    assert second["preference_fingerprint"] != first["preference_fingerprint"]


def test_gtfs_date_outside_coverage_is_rejected(tmp_path, monkeypatch):
    network = tmp_path / "network"
    network.mkdir()
    _write_gtfs(network / "public-transit.zip", start="20260101", end="20260131")
    config = _config(network)
    monkeypatch.setattr(routing, "_execute_r5r", _fake_engine)

    with pytest.raises(routing.RoutingError, match="outside GTFS calendar coverage"):
        routing.compute_routes(
            [{"id": "home", "lat": 41.89, "lon": -87.62}], config, tmp_path / "routes"
        )


def test_shortlist_limits_work_and_max_origins_blocks_accidental_bulk_run(tmp_path, monkeypatch):
    network = tmp_path / "network"
    network.mkdir()
    config = _config(network)
    config["people"][0]["modes"] = ["walk"]
    config["people"] = config["people"][:1]
    config["routing"]["max_origins"] = 1
    monkeypatch.setattr(routing, "_execute_r5r", _fake_engine)
    listings = [
        {"id": "shortlisted", "lat": 41.89, "lon": -87.62},
        {"id": "market-noise", "lat": 41.90, "lon": -87.61},
    ]

    with pytest.raises(routing.RoutingError, match="above max_origins=1"):
        routing.compute_routes(listings, config, tmp_path / "blocked")

    config["routing"]["listing_ids"] = ["shortlisted"]
    payload = routing.compute_routes(listings, config, tmp_path / "scoped")
    assert {row["listing_id"] for row in payload["results"]} == {"shortlisted"}
    assert payload["summary"]["origin_count"] == 1
    assert payload["summary"]["excluded_origin_count"] == 1


def test_newer_network_source_invalidates_stale_engine_cache(tmp_path, monkeypatch):
    network = tmp_path / "network"
    network.mkdir()
    cache = network / "network.dat"
    cache.write_bytes(b"old cache")
    source = network / "streets.osm.pbf"
    source.write_bytes(b"new streets")
    cache.touch()
    source.touch()
    cache_time = cache.stat().st_mtime_ns
    newer = cache_time + 1_000_000_000
    import os

    os.utime(source, ns=(newer, newer))
    config = _config(network)
    config["people"][0]["modes"] = ["walk"]
    config["people"] = config["people"][:1]
    monkeypatch.setattr(routing, "_execute_r5r", _fake_engine)

    with pytest.raises(routing.RoutingError, match="predates source"):
        routing.compute_routes(
            [{"id": "home", "lat": 41.89, "lon": -87.62}], config, tmp_path / "routes"
        )


def test_engine_orientation_correction_is_per_job_and_evidence_based():
    jobs = [
        {
            "job_id": "walk-return",
            "direction": "return",
            "mode": "walk",
            "destination_keys": "destination-a",
        },
        {
            "job_id": "transit-return",
            "direction": "return",
            "mode": "transit",
            "destination_keys": "destination-a",
        },
    ]
    # Unequal tables (3 homes, 1 destination) and unequal id namespaces match
    # the installed r5r 2.4.0 behavior observed in the live proof: only the
    # direct-WALK return job emitted the reverse of the requested orientation.
    rows = [
        {
            "job_id": "walk-return",
            "direction": "return",
            "mode": "walk",
            "from_id": "home-a",
            "to_id": "destination-a",
            "minutes": "35",
        },
        {
            "job_id": "walk-return",
            "direction": "return",
            "mode": "walk",
            "from_id": "home-b",
            "to_id": "destination-a",
            "minutes": "50",
        },
        {
            "job_id": "transit-return",
            "direction": "return",
            "mode": "transit",
            "from_id": "destination-a",
            "to_id": "home-c",
            "minutes": "28",
        },
    ]

    normalized = routing._normalize_engine_orientation(
        rows, jobs, {"home-a", "home-b", "home-c"}
    )
    walk = [row for row in normalized if row["job_id"] == "walk-return"]
    transit = [row for row in normalized if row["job_id"] == "transit-return"]
    assert {(row["from_id"], row["to_id"]) for row in walk} == {
        ("destination-a", "home-a"),
        ("destination-a", "home-b"),
    }
    assert [(row["from_id"], row["to_id"]) for row in transit] == [
        ("destination-a", "home-c")
    ]


def test_first_network_build_does_not_invalidate_its_own_cache(tmp_path, monkeypatch):
    network = tmp_path / "network"
    network.mkdir()
    (network / "streets.osm.pbf").write_bytes(b"public streets fixture")
    config = _config(network)
    config["people"] = config["people"][:1]
    config["people"][0]["modes"] = ["walk"]
    config["routing"]["cache"] = True
    listings = [{"id": "home", "lat": 41.89, "lon": -87.62}]
    calls = 0

    def building_engine(**kwargs):
        nonlocal calls
        calls += 1
        (network / "network.dat").write_bytes(b"new derived graph")
        (network / "network_settings.json").write_text('{"r5r_version":"fixture"}', encoding="utf-8")
        return _fake_engine(**kwargs)

    monkeypatch.setattr(routing, "_execute_r5r", building_engine)
    first = routing.compute_routes(listings, config, tmp_path / "routes")
    assert routing.routes_match(listings, config, first)
    second = routing.compute_routes(listings, config, tmp_path / "routes")
    assert second["cache"]["hit"] is True
    assert calls == 1


# --- MOTIS batches ------------------------------------------------------------

class FakeMotis:
    """A bus every ``headway`` minutes with a fixed ride, plus a slow walk.

    Durations are wait-included and one minute too long, as the real batch
    endpoint reports them.
    """

    def __init__(self, headway=10, ride=20, walk=50, batch=True):
        self.headway, self.ride, self.walk, self.batch = headway, ride, walk, batch
        self.calls = []
        self.fail_from = None
        self.stops = 0  # None at all, so nothing is ruled out by a first look.

    def __call__(self, request, timeout=None):
        url = urlsplit(request.full_url)
        body = json.loads(request.data) if request.data else None
        self.calls.append((url.path, body or dict(parse_qsl(url.query, keep_blank_values=True))))
        assert "goldblum/" in request.get_header("User-agent") and "https://" in request.get_header("User-agent")
        if self.fail_from is not None and len(self.calls) > self.fail_from:
            raise HTTPError(request.full_url, 503, "busy", {}, None)
        if url.path == "/api/v1/plan":
            return self._answer(self._plan(self.calls[-1][1]))
        if not self.batch:
            raise HTTPError(request.full_url, 404, "missing", {}, None)
        if url.path == matrix.REACH_PATH:
            query = self.calls[-1][1]
            clock = datetime.fromisoformat(query["time"].replace("Z", "+00:00"))
            minute = clock.hour * 60 + clock.minute
            slack = (minute - self.ride) % self.headway if query["arriveBy"] == "true" else -minute % self.headway
            # A line running north past the homes, two minutes slower every stop.
            return self._answer({"one": {}, "all": [
                {"place": {"lat": 41.8 + index / 500, "lon": -87.65}, "duration": self.ride + slack + 2 * index} for index in range(self.stops)
            ] + [{"place": {"lat": 41.7, "lon": -88 + index / 500}, "duration": 5} for index in range(self.stops)]})  # The rest of town.
        homes = len(body["many"])
        assert homes <= matrix.MAX_MANY
        if url.path == matrix.STREET_PATH:
            return self._answer([{"duration": 12 * 60}] * homes)
        clock = datetime.fromisoformat(body["time"].replace("Z", "+00:00"))
        minute = clock.hour * 60 + clock.minute
        slack = (minute - self.ride) % self.headway if body["arriveBy"] else -minute % self.headway
        return self._answer({
            "street_durations": [{"duration": self.walk * 60} if self.walk else {}] * homes,
            "transit_durations": [[{"duration": (self.ride + slack + 1) * 60, "transfers": 0}]] * homes,
        })

    def _plan(self, query):
        if query["transitModes"] == "":
            return {"direct": [{"duration": 12 * 60}], "itineraries": []}
        clock = datetime.fromisoformat(query["time"].replace("Z", "+00:00"))
        start = clock.replace(minute=0) - timedelta(hours=1)
        leaves = [start + timedelta(minutes=self.headway * index) for index in range(24)]
        return {"direct": [{"duration": self.walk * 60}], "itineraries": [
            {"startTime": leave.isoformat(), "endTime": (leave + timedelta(minutes=self.ride)).isoformat()}
            for leave in leaves
        ]}

    @staticmethod
    def _answer(value):
        return io.BytesIO(json.dumps(value).encode())


@pytest.fixture
def motis(monkeypatch):
    server = FakeMotis()
    monkeypatch.setattr(matrix.urlrequest, "urlopen", server)
    monkeypatch.setattr(matrix, "_sleep", lambda _: None)
    return server


def _motis_config(**destination) -> dict:
    return {
        "timezone": "America/Chicago",
        "routing": {"engine": "transitous", "date": "2026-10-06", "outbound_time": "08:00", "return_time": "17:30"},
        "people": [{
            "id": "p", "modes": ["walk", "transit"], "max_minutes": 25,
            "destinations": [{"id": "work", "lat": 41.88, "lon": -87.63, "days_per_week": 5, **destination}],
        }],
    }


def _homes(count):
    return [{"id": str(index), "lat": round(41.8 + index / 1000, 4), "lon": -87.65} for index in range(count)]


def test_batches_cover_many_homes_and_only_new_homes_are_asked_again(tmp_path, motis):
    config = _motis_config(arrive_by="09:00")
    seen = []
    first = routing.compute_routes(_homes(300), config, tmp_path, progress=seen.append)
    assert seen == sorted(seen) and seen[-1] == 1 and len(seen) == 8
    # Three chunks of homes x five times x two directions; walking comes free.
    assert first["status"] == "success"
    # A first look finds no local stops, so it rules nothing out: one request each way.
    assert first["engine"]["metadata"]["requests_made"] == len(motis.calls) == 32
    motis.calls.clear()
    second = routing.compute_routes(_homes(310), config, tmp_path)
    assert len(motis.calls) == 10
    assert all(len(body["many"]) == 10 for _, body in motis.calls)
    assert len(second["results"]) == 620
    assert json.loads((tmp_path / "motis" / "usage.json").read_text(encoding="utf-8"))["requests"] == 42


def test_homes_clearly_too_far_cost_no_exact_request(tmp_path, motis):
    motis.stops = 60  # Reaches 41.918, 138 minutes out; the homes run on to 42.8.
    homes = _homes(1000)
    config = _motis_config(arrive_by="09:00")  # A limit of 25 minutes.
    payload = routing.compute_routes(homes, config, tmp_path)
    asked = [body for path, body in motis.calls if path != matrix.REACH_PATH]
    assert len(motis.calls) - len(asked) == 6  # Three clock times each way.
    exact = {tuple(map(float, home.split(","))) for body in asked for home in body["many"]}
    assert all(lat < 41.85 or 41.86 < lat < 41.9 for lat, _ in exact)  # Near the line, or a walk from work.
    assert len(exact) < 128 and len(asked) == 10  # All 1,000 would take 80.
    rows = {row["listing_id"]: row for row in payload["results"] if row["mode"] == "transit"}
    assert len(rows) == 1000 and "rough" not in rows["0"] and rows["0"]["outbound_minutes"] == pytest.approx(20, abs=2.5)
    assert rows["60"]["rough"] and 35 < rows["60"]["outbound_minutes"] < 90
    people = config["people"]
    standing = {row["listing_id"]: row["people"][0] for row in routing.rank_listings(homes, people, payload)}
    assert standing["0"]["status"] == "timed" and "rough" not in standing["0"]
    assert standing["60"]["status"] == standing["999"]["status"] == "over" and standing["60"]["rough"] and standing["999"]["worst_leg_minutes"] == 90
    # A longer limit times the homes it lets in, asking for no new list of stops.
    motis.calls.clear()
    people[0]["max_minutes"] = 45
    again = routing.compute_routes(homes, config, tmp_path)
    assert motis.calls and all(path != matrix.REACH_PATH for path, _ in motis.calls)
    assert not next(row for row in again["results"] if row["listing_id"] == "60").get("rough")


def test_only_the_homes_worth_it_are_timed_exactly(tmp_path, motis):
    motis.stops = 60
    payload = routing.compute_routes(_homes(1000), _motis_config(arrive_by="09:00"), tmp_path, exact={"0", "1", "999"})
    asked = {home for path, body in motis.calls if path != matrix.REACH_PATH for home in body["many"]}
    assert len(asked) == 2 and len(motis.calls) == 16  # Three rough looks and five exact ones each way.
    rows = {row["listing_id"]: row for row in payload["results"] if row["mode"] == "transit"}
    assert "rough" not in rows["0"] and rows["2"]["rough"] and rows["999"]["rough"]
    assert abs(rows["2"]["outbound_minutes"] - rows["1"]["outbound_minutes"]) < 12


def test_a_far_bike_ride_is_ruled_out_without_asking(tmp_path, motis):
    config = _motis_config()
    config["people"][0].update(modes=["bike"], max_minutes=20)
    payload = routing.compute_routes(_homes(1000), config, tmp_path)
    rows = {row["listing_id"]: row for row in payload["results"]}
    assert rows["999"]["rough"] and rows["999"]["outbound_minutes"] > 100 and "rough" not in rows["80"]
    assert len(motis.calls) == 4  # About 160 homes near work, two chunks each way.


def test_typical_trip_removes_waiting_and_bad_day_keeps_it(tmp_path, motis):
    payload = routing.compute_routes(_homes(1), _motis_config(arrive_by="09:00"), tmp_path)
    row = next(row for row in payload["results"] if row["mode"] == "transit")
    assert row["arrive_by"] == "09:00"
    assert row["outbound_minutes"] == pytest.approx(20, abs=2.5)
    assert row["return_minutes"] == pytest.approx(20, abs=2.5)
    assert row["outbound_bad_day_minutes"] == 25  # 20 riding + 5 early at one sampled deadline
    ranked = routing.rank_listings(_homes(1), _motis_config()["people"], payload)[0]["people"][0]
    assert ranked["over_cap"] is False
    assert ranked["bad_day_leg_minutes"] == 25 and ranked["bad_day_over_cap"] is False
    deadlines = {body["time"] for _, body in motis.calls if body["arriveBy"]}
    assert max(deadlines) == "2026-10-06T14:00:00Z" and min(deadlines) == "2026-10-06T13:40:00Z"


def test_departure_time_still_works_and_return_samples_onward(tmp_path, motis):
    payload = routing.compute_routes(_homes(1), _motis_config(), tmp_path)
    assert payload["results"][0]["arrive_by"] is None
    outward = sorted(body["time"][11:16] for _, body in motis.calls if body["arriveBy"])
    homeward = sorted(body["time"][11:16] for _, body in motis.calls if not body["arriveBy"])
    assert outward == ["13:30", "13:35", "13:40", "13:45", "13:50"]  # leaving at 8:00 local
    assert homeward == ["22:30", "22:35", "22:40", "22:45", "22:50"]


def test_samples_of_one_trip_are_not_counted_as_different_trips():
    # The same train, seen from five clock times, then a missing majority.
    typical, bad_day = matrix.summarize_samples([41, 36, 31, 26, 21], 5)
    assert (typical, bad_day) == (17.5, 40)
    assert matrix.summarize_samples([30, None, None, None, 30], 5) == (None, None)
    assert matrix.summarize_samples([31], 5) == (30, 30)


def test_street_modes_need_one_request_per_direction_and_shared_workplaces_share_it(tmp_path, motis):
    config = _motis_config()
    config["people"][0]["modes"] = ["bike"]
    config["people"].append({**json.loads(json.dumps(config["people"][0])), "id": "q"})
    payload = routing.compute_routes(_homes(2), config, tmp_path)
    assert [path for path, _ in motis.calls] == [matrix.STREET_PATH] * 2
    assert {row["outbound_minutes"] for row in payload["results"]} == {12}
    assert {row["outbound_bad_day_minutes"] for row in payload["results"]} == {12}


def test_server_without_batches_falls_back_to_plan(tmp_path, motis):
    motis.batch = False
    config = _motis_config(arrive_by="09:00")
    config["routing"].update(engine="motis", motis_url="http://127.0.0.1:8080/api/v1/plan")
    payload = routing.compute_routes(_homes(3), config, tmp_path)
    transit = [row for row in payload["results"] if row["mode"] == "transit"]
    assert payload["engine"]["metadata"]["batched"] is False
    assert [path for path, _ in motis.calls].count("/api/v1/plan") == 6
    assert {row["outbound_minutes"] for row in transit} == {20}
    assert {row["outbound_bad_day_minutes"] for row in transit} == {29}


def test_failed_requests_are_reported_not_saved_as_missing_routes(tmp_path, motis):
    config = _motis_config()
    motis.fail_from = 0
    with pytest.raises(routing.RoutingError, match="unavailable right now.*HTTP 503"):
        routing.compute_routes(_homes(2), config, tmp_path)
    assert len(motis.calls) == 3  # one request, retried twice, then no more knocking

    motis.calls.clear()
    motis.fail_from = 5  # the morning works, the evening does not
    partial = routing.compute_routes(_homes(2), config, tmp_path)
    assert partial["status"] == "partial" and partial["warnings"]
    assert {row["unavailable_reason"] for row in partial["results"]} == {"routing_request_failed"}

    motis.calls.clear()
    motis.fail_from = None
    assert routing.compute_routes(_homes(2), config, tmp_path)["status"] == "success"
    assert len(motis.calls) == 5


def test_public_service_stops_at_its_daily_limit(tmp_path, motis, monkeypatch):
    monkeypatch.setattr(matrix, "PUBLIC_DAILY_LIMIT", 7)
    payload = routing.compute_routes(_homes(1), _motis_config(), tmp_path)
    assert len(motis.calls) == 7
    assert "run it again tomorrow" in payload["warnings"][0]
    # The limit is on any 24 hours, so a run just after midnight still counts the evening's requests.
    usage = tmp_path / "motis" / "usage.json"
    now = datetime.now(timezone.utc)
    for ago, asked in ((23, 0), (25, 7)):
        usage.write_text(json.dumps({"hours": {(now - timedelta(hours=ago)).strftime("%Y-%m-%dT%H"): 7}}), encoding="utf-8")
        motis.calls.clear()
        try:
            routing.compute_routes([{"id": "z", "lat": 41.9 + ago / 1000, "lon": -87.65}], _motis_config(), tmp_path)
        except routing.RoutingError as exc:
            assert "today's limit" in str(exc)
        assert len(motis.calls) == asked


def test_automatic_date_skips_holidays_and_does_not_expire_saved_routes(tmp_path, motis, monkeypatch):
    class Clock(datetime):
        today_is = datetime(2026, 12, 22, 12)

        @classmethod
        def now(cls, tz=None):
            return cls.today_is.replace(tzinfo=tz)

    monkeypatch.setattr(routing, "datetime", Clock)
    config = _motis_config()
    config["routing"].pop("date")
    payload = routing.compute_routes(_homes(1), config, tmp_path)
    assert payload["results"][0]["date"] == "2027-01-05"
    Clock.today_is = datetime(2027, 1, 7, 12)
    assert routing.routes_match(_homes(1), config, payload)
    again = routing.compute_routes(_homes(1), config, tmp_path)
    assert again["cache"]["hit"] is False and again["results"][0]["date"] == "2027-01-12"


def _rows(home, **modes):
    """One person's answers for one home: minutes, or why there are none."""
    return [{"listing_id": home, "person_id": "a", "destination_id": "w", "mode": mode, "outbound_minutes": value if isinstance(value, (int, float)) else None,
             "return_minutes": value if isinstance(value, (int, float)) else None, "roundtrip_valid": isinstance(value, (int, float)),
             "unavailable_reason": value if isinstance(value, str) else None} for mode, value in modes.items()]


def _standing(results, modes, cap=35, home="h"):
    people = [{"id": "a", "modes": list(modes), "max_minutes": cap, "destinations": [{"id": "w"}]}]
    return routing.rank_listings([{"id": home}], people, {"results": results})[0]["people"][0]


@pytest.mark.parametrize("answers,status", [
    ({"transit": 22, "bike": 55}, "timed"),
    ({"transit": 50, "bike": 55}, "over"),
    ({"transit": "routing_request_failed", "bike": 55}, "unknown"),
    ({"transit": "routing_request_failed", "bike": 20}, "timed"),
    ({"transit": "route_not_found", "bike": 55}, "over"),
    ({"transit": "route_not_found", "bike": "route_not_found"}, "no_trip"),
    ({"transit": "listing_coordinates_missing", "bike": "listing_coordinates_missing"}, "unknown"),
    ({}, "unknown"),
])
def test_where_a_person_stands_when_the_router_knows_the_workplace(answers, status):
    others = _rows("other", transit=10, bike=10)
    person = _standing(_rows("h", **answers) + others, ("transit", "bike"))
    assert person["status"] == status and person["over_cap"] is (status == "over")
    assert (person["worst_leg_minutes"] is None) is (status in ("unknown", "no_trip"))


def test_no_timetable_for_a_workplace_is_not_the_same_as_no_trip():
    far, near = _rows("h", transit="route_not_found", walk="route_not_found"), _rows("near", walk=12)
    on_foot = [{**_rows("near", transit=12)[0], "on_foot": True}]
    assert _standing(far + near, ("walk", "transit"))["status"] == "unknown"
    assert _standing(far + near + on_foot, ("walk", "transit"))["status"] == "unknown"  # Walking there is no sign of a bus.
    assert _standing(far + near + _rows("near", transit=12), ("walk", "transit"))["status"] == "unknown"  # Rows saved before on_foot.
    assert _standing(far + near + _rows("near", transit=9), ("walk", "transit"))["status"] == "no_trip"
