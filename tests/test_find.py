import io
import json
from pathlib import Path
import threading
import time
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
import housing

from housing import cli, find, reach, routing
from housing.config import default_config, load_config, save_config
from housing.ranking import score_all
from housing.routing import rank_listings
from housing.server import Handler
from housing.store import Store

HOMES = [
    {"id": "near", "address": "1 Invented St, Austin, TX", "rent": 3000, "bedrooms": 3, "bathrooms": 2, "lat": 30.30, "lon": -97.74},
    {"id": "far", "address": "2 Invented St, Austin, TX", "rent": 2400, "bedrooms": 3, "bathrooms": 2, "lat": 30.45, "lon": -97.74},
    {"id": "lost", "address": "3 Invented St, Austin, TX", "rent": 2700, "bedrooms": 3, "bathrooms": 2},
]


def rows(items):
    return [{"source": "fake", "source_id": r["id"], **r} for r in items]


@pytest.fixture
def world(monkeypatch):
    """A city with one working source, one broken source, an address book and a router that all stay offline."""
    told = {"homes": list(HOMES), "timed": [], "looked_up": []}
    sources = [{"id": n, "name": n.title(), "adapter": "json", "url": f"https://{n}.example/x", "enabled": True, "catalog_source": True,
                "permission_note": "test", "max_pages": 1, "max_listings": 50, "search": {}} for n in ("fake", "broken")]
    monkeypatch.setattr("housing.sources.default_sources", lambda city, search=None: json.loads(json.dumps(sources)))

    def collect_source(source, settings=None):
        if source["id"] == "broken":
            raise KeyError("layout changed")
        return {"status": "success", "message": "", "requests": 2, "listings": rows(told["homes"])}

    def geocode_any(address, cache, **kwargs):
        told["looked_up"].append(address)
        places = {"500 W 2nd St, Austin, TX": (30.2657, -97.7488), "3 Invented St, Austin, TX": (30.31, -97.74)}
        matches = [{"address": address.upper(), "lat": places[address][0], "lon": places[address][1]}] if address in places else []
        if address.startswith("Springfield"):
            matches = [{"address": "SPRINGFIELD, IL", "lat": 39.8, "lon": -89.6}]
        return {"matches": matches, "provider": "test", "cached": False}

    def query(endpoint, a, b, c, d, mode, when, **kwargs):
        told["timed"].append((a, c, mode))
        return 60.0 if max(a, c) > 30.4 else 20.0

    monkeypatch.setattr("housing.collectors.collect_source", collect_source)
    monkeypatch.setattr("housing.geocode.geocode_any", geocode_any)
    monkeypatch.setattr(find, "_transitous", lambda *a, **k: [])
    monkeypatch.setattr(find, "has_timetable", lambda config, spots: told.get("timetable", True))

    def compute(listings, config, output, **_):
        listings = list(listings)
        told["computed"] = [r["id"] for r in listings]
        results = []
        for row in listings:
            for person in config["people"]:
                for mode in person["modes"]:
                    minutes = query("", row["lat"], 0, 30.26, 0, mode, "")
                    results.append({"listing_id": row["id"], "person_id": person["id"], "destination_id": "work", "mode": mode,
                                    "outbound_minutes": minutes, "return_minutes": minutes, "roundtrip_valid": True})
        return {"schema_version": routing.SCHEMA_VERSION, "status": "success", "results": results,
                "config_fingerprint": routing.config_fingerprint(config), "preference_fingerprint": routing._preference_fingerprint(config),
                "request_fingerprint": routing.request_fingerprint(listings, config)}

    monkeypatch.setattr(routing, "compute_routes", compute)
    return told


ASK = {"city": "Austin, TX", "beds": "3", "baths": 2, "budget": "$1,100", "work": ["Alex: 500 W 2nd St, 35 min, transit"]}


@pytest.mark.parametrize("text,expected", [
    ("Alex: 500 W 2nd St, 35 min, transit", ("Alex", "500 W 2nd St", 35, ["transit", "walk"])),
    ("Sam: UT Austin, 25 min, bike", ("Sam", "UT Austin", 25, ["bike"])),
    ("Sam: 30.2672, -97.7431, 25, bike or bus", ("Sam", "30.2672, -97.7431", 25, ["bike", "transit", "walk"])),
    ("30.2672,-97", (None, "30.2672, -97", None, None)),
    ("500 W 2nd St, Austin, TX 78701", (None, "500 W 2nd St, Austin, TX 78701", None, None)),
    ("Jo: Kings Cross, London, 40 min by tube", ("Jo", "Kings Cross, London", 40, ["transit", "walk"])),
    ("Jo: Depot, driving, 20 minutes", ("Jo", "Depot", 20, ["drive"])),
])
def test_workplaces_are_read_the_way_people_write_them(text, expected):
    parsed = find.parse_work(text)
    assert (parsed["name"], parsed["place"], parsed["minutes"], parsed["modes"]) == expected


def test_find_goes_from_nothing_to_a_ranked_shortlist_despite_a_broken_source(tmp_path, world):
    store, lines = Store(tmp_path), []
    result = find.run_find(store, ASK, lambda stage, status, message: lines.append((stage, status, message)))
    assert result["status"] == "partial" and "layout changed" in result["problems"][0]
    assert result["counts"] == {"homes": 3, "new": 3, "passing": 2, "to_check": 0, "untimed": 0, "income_restricted": 0}
    assert {r["id"] for r in result["top"]} == {"fake:near", "fake:lost"}  # The far one is over Alex's limit.
    assert result["top"][0]["commutes"] == [{"name": "Alex", "minutes": 20, "mode": "transit", "cap": 35, "over": False, "status": "timed", "rough": False}]
    assert result["workplaces"][0]["matched"] == "500 W 2ND ST, AUSTIN, TX"
    config = load_config(tmp_path)
    assert config["search"]["residents"] == 3 and config["search"]["max_rent"] == 3300
    assert any(s == "workplaces" and "500 W 2ND ST" in m for s, _, m in lines)
    text = find.table(result)
    assert "$900" in text and "20t" in text and "500 W" not in text.upper()
    assert max(map(len, text.splitlines())) <= 110


def test_running_again_keeps_the_search_and_times_only_new_homes(tmp_path, world):
    store = Store(tmp_path)
    find.run_find(store, ASK)
    observations = store.status()["observations"]
    world["homes"].append({"id": "new", "address": "4 Invented St, Austin, TX", "rent": 2900, "bedrooms": 3, "bathrooms": 2, "lat": 30.29, "lon": -97.75})
    world["looked_up"].clear()
    result = find.run_find(store, {})
    assert world["computed"] == ["fake:new"] and result["counts"]["passing"] == 3 and result["counts"]["new"] == 1
    assert store.status()["observations"] == observations + 1  # Unchanged homes are not stored again.
    assert world["looked_up"] == []  # A location found once is kept.
    again = find.run_find(store, {"budget": 1200, "work": ["Alex: 30.26, -97.75, 40 min"]})
    assert again["search"]["max_rent"] == 3600 and again["search"]["min_bedrooms"] == 3
    person, = load_config(tmp_path)["people"]
    assert person["max_minutes"] == 40 and person["destinations"][0]["lat"] == 30.26 and person["modes"] == ["transit", "walk"]


def test_a_failed_router_leaves_a_usable_shortlist(tmp_path, world, monkeypatch):
    monkeypatch.setattr(routing, "compute_routes", lambda *a, **k: (_ for _ in ()).throw(routing.RoutingError("router down")))
    result = find.run_find(Store(tmp_path), ASK)
    assert result["counts"]["homes"] == 3 and len(result["top"]) == 3
    assert any("router down" in p for p in result["problems"])


def test_a_workplace_that_cannot_be_placed_stops_the_search_before_any_site_is_read(tmp_path, world, monkeypatch):
    monkeypatch.setattr(find.cli, "collect", lambda *a, **k: pytest.fail("a rental site was read"))
    with pytest.raises(find.NeedsAnswer) as asked:
        find.run_find(Store(tmp_path), {**ASK, "work": ASK["work"] + ["Sam: Nowhere Ltd, 20 min", "Kim: Springfield Plant"]})
    said = str(asked.value)
    assert '"Nowhere Ltd" was not found' in said and "far from Austin" in said and "SPRINGFIELD, IL" in said and "No rental site has been read yet" in said
    saved = load_config(tmp_path)
    assert [p["name"] for p in saved["people"]] == ["Alex"]  # What was found is kept, and the form shows the rest as typed, with why.
    assert [(p["name"], p["place"]) for p in saved["not_placed"]] == [("Sam", "Nowhere Ltd"), ("Kim", "Springfield Plant")]
    assert "far from Austin" in saved["not_placed"][1]["why"]


COLUMBUS = {"city": "Columbus, OH", "center": [39.9612, -82.9988], "currency": "USD"}
STATEHOUSE_COURT = {"address": "1 STATEHOUSE CT, DAYTON, OH, 45459", "lat": 39.64, "lon": -84.05}
STATEHOUSE = {"address": "Ohio Statehouse, 1, South High Street, Columbus, Franklin County, Ohio, 43215, United States", "lat": 39.9613, "lon": -82.9988}


@pytest.fixture
def maps(monkeypatch):
    """Two address services: the Census, which knows only streets, and OpenStreetMap."""
    known = {"census": [], "nominatim": [], "asked": []}

    def geocode_any(query, cache, *, provider="auto", **_):
        known["asked"].append(provider)
        found = known["nominatim"] if provider == "nominatim" else known["census"] or known["nominatim"]
        return {"matches": found, "provider": provider}

    monkeypatch.setattr("housing.geocode.geocode_any", geocode_any)
    monkeypatch.setattr(find, "_transitous", lambda *a, **k: [])
    return known


def test_a_building_is_looked_up_by_name_and_not_as_a_street(tmp_path, maps):
    maps.update(census=[STATEHOUSE_COURT], nominatim=[STATEHOUSE])
    spot = find.locate("Ohio Statehouse", Store(tmp_path), COLUMBUS)
    assert (spot["lat"], spot["lon"]) == (39.9613, -82.9988) and set(maps["asked"]) == {"nominatim"}
    maps["census"] = [{"address": "1 S HIGH ST, COLUMBUS, OH, 43215", "lat": 39.96, "lon": -83.0}]
    assert find.locate("1 South High St", Store(tmp_path), COLUMBUS)["lat"] == 39.96
    assert maps["asked"][-1] == "auto"


def test_a_match_in_another_town_is_asked_about_unless_the_town_was_typed(tmp_path, maps):
    maps["nominatim"] = [STATEHOUSE_COURT]
    with pytest.raises(ValueError, match=r"only matched somewhere far from Columbus, OH: 1 STATEHOUSE CT, DAYTON, OH, 45459, about 6\d miles away. If that is the place, add its town"):
        find.locate("Ohio Statehouse", Store(tmp_path), COLUMBUS)
    assert find.locate("1 Statehouse Court, Dayton", Store(tmp_path), COLUMBUS)["lat"] == 39.64


def test_a_city_with_no_bus_times_is_said_before_any_site_is_read(tmp_path, world, monkeypatch):
    world["timetable"] = False
    store, collect = Store(tmp_path), find.cli.collect
    monkeypatch.setattr(find.cli, "collect", lambda *a, **k: pytest.fail("a rental site was read"))
    with pytest.raises(find.NeedsAnswer, match="no bus or train times for Austin, TX.*can't time the trip for Alex. Choose bike, walk or drive"):
        find.run_find(store, ASK)
    assert load_config(tmp_path)["no_timetable"] is True
    prepared = find.run_find(store, ASK, prepare=True)
    assert any("no bus or train times" in p for p in prepared["problems"])
    # Someone who also cycles can still be timed, so the search goes on and says what it left out.
    monkeypatch.setattr(find.cli, "collect", collect)
    result = find.run_find(store, {**ASK, "work": ["Alex: 500 W 2nd St, 35 min, transit or bike"]})
    assert result["counts"]["passing"] and any("timed without them" in p for p in result["problems"])
    world["timetable"] = True
    find.run_find(store, ASK)
    assert "no_timetable" not in load_config(tmp_path)


def test_one_long_distance_coach_stop_is_not_a_bus_network(monkeypatch):
    stops, asked = [], []

    def answer(url):
        asked.append(url)
        return {"all": [{"place": {"lat": 40 + n / 500, "lon": -83}, "duration": 10} for n in range(stops[len(asked) - 1])]}

    monkeypatch.setattr(reach, "_get", answer)
    here = {**default_config("Columbus, OH"), "center": [39.96, -83.0]}
    stops[:] = [1, 2]
    assert reach.has_timetable(here, [(39.99, -83.01), (39.96, -83.0)]) is False and len(asked) == 2
    stops[:], asked[:] = [15], []  # Milwaukee, whose own buses are missing from the planner
    assert reach.has_timetable(here, [(43.04, -87.91)]) is False
    stops[:], asked[:] = [200], []
    assert reach.has_timetable(here, [(39.99, -83.01), (39.96, -83.0)]) is True and len(asked) == 1  # Volunteers run it, so ask once.
    monkeypatch.setattr(reach, "_get", lambda url: (_ for _ in ()).throw(RuntimeError("busy")))
    assert reach.has_timetable(here, [(39.99, -83.01)]) is None


VARSITY = {"address": "Statehouse Varsity, 1500, North Pearl Street, University District, Columbus, Franklin County, Ohio, 43201, United States", "lat": 39.9936, "lon": -83.0045}
PLANNER = [{"name": "Statehouse Parking", "lat": 39.9611, "lon": -83.0002}, {"name": "Statehouse Varsity", "lat": 39.9936, "lon": -83.0045},
           {"name": "Ohio Statehouse", "lat": 39.9617, "lon": -82.9995, "areas": [{"name": "Columbus", "default": True}]}]


def test_a_similar_name_in_the_right_city_gives_way_to_the_exact_one(tmp_path, maps, monkeypatch):
    maps["nominatim"] = [VARSITY]
    monkeypatch.setattr(find, "_transitous", lambda *a, **k: PLANNER)
    spot = find.locate("Ohio Statehouse", Store(tmp_path), COLUMBUS)
    assert (spot["lat"], spot["lon"], spot["matched"]) == (39.9617, -82.9995, "Ohio Statehouse")


def test_a_place_with_no_exact_match_is_asked_about_and_the_answer_is_kept(tmp_path, world, monkeypatch):
    near = {**VARSITY, "address": VARSITY["address"].replace("Columbus", "Austin").replace("Ohio", "Texas").replace("Franklin", "Travis"), "lat": 30.28, "lon": -97.74}
    monkeypatch.setattr("housing.geocode.geocode_any", lambda *a, **k: {"matches": [near], "provider": "test"})
    collect = find.cli.collect
    monkeypatch.setattr(find.cli, "collect", lambda *a, **k: pytest.fail("a rental site was read"))
    store, label = Store(tmp_path), "Statehouse Varsity, 1500 North Pearl Street, University District, Austin, Texas"
    with pytest.raises(find.NeedsAnswer, match=f'"Ohio Statehouse" has no exact match near Austin, TX. Did you mean "{label}"[?]'):
        find.run_find(store, {**ASK, "work": ["Alex: Ohio Statehouse, 35 min, transit"]})
    assert load_config(tmp_path)["not_placed"][0]["maybe"] == [{"matched": label, "lat": 30.28, "lon": -97.74}]
    # Given back as written, it is that spot, with no second lookup, now and when the form is sent again.
    monkeypatch.setattr("housing.geocode.geocode_any", lambda place, *a, **k: pytest.fail("looked up again") if "Pearl" in place else {"matches": []})
    monkeypatch.setattr(find.cli, "collect", collect)
    for _ in range(2):
        placed, = find.run_find(store, {**ASK, "work": [f"Alex: {label}, 35 min, transit"]})["workplaces"]
        assert (placed["matched"], placed["lat"]) == (label, 30.28)


def test_searching_again_keeps_a_saved_workplace_where_it_is(tmp_path, monkeypatch):
    monkeypatch.setattr("housing.geocode.geocode_any", lambda *a, **k: pytest.fail("looked up again"))
    saved = {**COLUMBUS, "people": [{"id": "sam", "name": "Sam", "destinations": [{"id": "work", "name": "Main Library", "lat": 39.961, "lon": -82.989}]}]}
    assert find.locate("main library", Store(tmp_path), saved)["lat"] == 39.961
    moved = {**saved, "city": "Austin, TX", "center": [30.27, -97.74]}  # the same name in another city is another place
    monkeypatch.setattr("housing.geocode.geocode_any", lambda *a, **k: {"matches": [], "provider": "test"})
    monkeypatch.setattr(find, "_transitous", lambda *a, **k: [])
    with pytest.raises(ValueError):
        find.locate("Main Library", Store(tmp_path), moved)


def test_a_name_that_several_places_share_is_asked_about(tmp_path, maps):
    shops = [{"address": f"Whole Foods Market, {number}, {road}, Columbus, Franklin County, Ohio, United States", "lat": lat, "lon": -83.0}
             for number, road, lat in ((1555, "West Lane Avenue", 40.0), (3670, "West Dublin-Granville Road", 40.1))]
    maps["nominatim"] = shops
    with pytest.raises(find.UnsurePlace, match="is more than one place near Columbus, OH") as asked:
        find.locate("Whole Foods Market", Store(tmp_path), COLUMBUS)
    assert [spot["lat"] for spot in asked.value.maybe] == [40.0, 40.1]
    assert find.locate("Whole Foods Market, 1555 W Lane Ave", Store(tmp_path), COLUMBUS)["lat"] == 40.0


@pytest.mark.parametrize("place, address, same", [
    ("Ohio Statehouse", STATEHOUSE["address"], True),
    ("Ohio Statehouse Columbus OH", STATEHOUSE["address"], True),
    ("Ohio Statehouse", VARSITY["address"], False),
    ("Ohio Statehouse", "Statehouse Parking, Columbus", False),
    ("Ohio State University", "The Ohio State University, 281, West Lane Avenue, Columbus, Ohio", True),
    ("St. Ann's Hospital", "Saint Anns Hospital, 500, South Cleveland Avenue, Columbus, Ohio", True),
    ("University of Columbus", "University, Columbus, Ohio", False),
    ("Nationwide", "Nationwide Children's Hospital, Columbus, Ohio", False),
    ("Willis Tower, 233 South Wacker Drive", "Willis Tower, 233, South Wacker Drive, Loop, Chicago, Illinois", True),
    ("Willis Tower, 100 Main St", "Willis Tower, 233, South Wacker Drive, Loop, Chicago, Illinois", False),
    ("500 West Second Street Suite 1200, Columbus, OH 43215", "500 W 2ND ST, COLUMBUS, OH, 43215", True),
    ("500 W 2nd St", "Some Company, 500, West 2nd Street, Columbus, Ohio", True),
    ("500 W 2nd St", "510 W 2ND ST, COLUMBUS, OH, 43215", False),
    ("100 High St N", "100 S HIGH ST, COLUMBUS, OH, 43215", False),
    ("500 W 2nd St", "West 2nd Street, Columbus, Ohio", False),
    ("High St & Broad St", "S HIGH ST & E BROAD ST, COLUMBUS, OH, 43215", True),
    ("Johnson and Johnson", "Johnson Street, Columbus, Ohio", False),
    ("Friedrichstraße 43, Berlin", "43, Friedrichstraße, Mitte, Berlin, 10117, Deutschland", True),
    ("Łódź Café", "Łódź Cafe, 3, Piotrkowska, Łódź", True),
])
def test_only_the_whole_name_or_the_whole_address_is_an_exact_match(place, address, same):
    assert find.is_the_place(place, address, "Columbus, OH") is same


@pytest.mark.parametrize("address,known", [
    ("Austin, TX", False), ("Austin, TX 78704", False), ("Hyde Park, Austin", False), ("London E8", False), (None, False),
    ("500 W 2nd St, Austin, TX", True), ("12000 Metric Blvd, Austin", True), ("Duval St, Austin", True), ("E 38th & Duval", True),
    ("London E8 3PN", True), ("Examplestrasse 12, 10115 Berlin", True), ("Oranienstraße, Berlin", True),
])
def test_an_area_is_not_an_address(address, known):
    assert cli.names_a_street(address) is known


def test_ads_naming_only_a_town_get_no_invented_commute(tmp_path, world):
    world["homes"] = [{"id": "vague", "title": "Bright three bed", "address": "Austin, TX", "rent": 900, "bedrooms": 3, "bathrooms": 2}, HOMES[0]]
    result = find.run_find(Store(tmp_path), ASK)
    assert "Austin, TX" not in world["looked_up"]
    assert [r["id"] for r in result["top"]] == ["fake:near", "fake:vague"] and result["top"][1]["commutes"][0]["minutes"] is None
    assert "Bright three bed" in find.table(result)


def test_saved_commutes_survive_a_new_untimed_home(tmp_path, world):
    store = Store(tmp_path)
    find.run_find(store, ASK)
    store.import_rows([{"id": "late", "rent": 2000, "lat": 30.2, "lon": -97.7}])
    value = cli.state(store)
    assert value["routes"]["status"] == "partial" and "1 home not timed" in value["routes"]["message"]
    assert sum(r["complete"] for r in value["rankings"]) == 3
    config = load_config(tmp_path)
    config["people"][0]["destinations"][0]["lat"] += 0.1
    save_config(tmp_path, config)
    assert cli.state(store)["routes"]["status"] == "stale"


def test_one_person_over_their_limit_fails_a_home_even_if_another_trip_is_unknown():
    people = [{"id": i, "name": i.upper(), "modes": ["bike"], "max_minutes": 35, "destinations": [{"id": "w"}]} for i in "ab"]
    value = {"config": {"people": people}, "listings": [{"id": "x"}],
             "scored": [], "rankings": rank_listings([{"id": "x"}], people, {"results": [
                 {"listing_id": "x", "person_id": "a", "destination_id": "w", "mode": "bike", "outbound_minutes": 66.0, "return_minutes": 60.0,
                  "roundtrip_valid": True},
                 {"listing_id": "x", "person_id": "b", "destination_id": "w", "mode": "bike", "outbound_minutes": None, "return_minutes": None,
                  "roundtrip_valid": False, "unavailable_reason": "routing_request_failed"}]})}
    value["scored"] = score_all(value["listings"], value["config"], value["rankings"])
    row, = find.home_rows(value)
    assert row["passes"] is False and row["over_limits"] == ["commute"] and row["commutes"][0]["over"]


def test_a_second_city_does_not_overwrite_the_first(tmp_path, world):
    store = Store(tmp_path)
    find.run_find(store, ASK)
    with pytest.raises(ValueError, match="--workspace denver find"):
        find.run_find(store, {"city": "Denver, CO"})
    assert find.run_find(store, {"city": "austin"})["city"] == "Austin, TX"


def test_an_unlisted_city_gets_its_own_timezone_and_currency(tmp_path, world, monkeypatch):
    monkeypatch.setattr(find, "resolve_city_meta", lambda city: {"timezone": "UTC", "currency": "USD", "matched": False})
    monkeypatch.setattr("housing.geocode.geocode_nominatim", lambda *a: {"matches": [{"address": "Gdynia, Polska", "lat": 54.5, "lon": 18.5}]})
    monkeypatch.setattr(find, "_transitous", lambda path, **k: [{"tz": "Europe/Warsaw", "country": "PL"}] if path == "reverse-geocode" else [])
    find.run_find(Store(tmp_path), {"city": "Gdynia"})
    config = load_config(tmp_path)
    assert (config["timezone"], config["currency"], config["center"]) == ("Europe/Warsaw", "PLN", [54.5, 18.5])


def test_questions_are_asked_only_for_a_first_search():
    answers = iter(["", "Austin, TX", "two", "2", "", "", "1,100", "Alex: , 5 min", "Alex: UT Austin, 25 min, bike", ""])
    asked = find.ask_missing({}, None, lambda prompt: next(answers))
    assert asked["city"] == "Austin, TX" and asked["beds"] == 2 and asked["baths"] is None and asked["budget"] == 1100
    assert asked["work"] == ["Alex: UT Austin, 25 min, bike"]
    assert find.ask_missing({"city": None}, {"city": "Austin"}, lambda prompt: pytest.fail("asked")) == {"city": None}


def test_find_command_keeps_json_clean_and_never_opens_the_app(tmp_path, world, capsys):
    base = ["--workspace", str(tmp_path / "s"), "find"]
    assert cli.main([*base, "Austin, TX", "--beds", "3", "--budget", "1100", "--work", ASK["work"][0], "--json"]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["counts"]["homes"] == 3 and "[3/7] Collecting apartments" in out.err
    assert cli.main([*base, "--no-open"]) == 0
    assert "Top 2 of 2" in capsys.readouterr().out
    assert cli.main(["--workspace", str(tmp_path / "t"), "find", "--json"]) == 1
    assert "Name a city" in json.loads(capsys.readouterr().err)["error"]
    assert not (tmp_path / "t").exists()


def test_bare_command_opens_the_app_for_people_and_prints_help_for_scripts(tmp_path, monkeypatch, capsys):
    opened = []
    monkeypatch.setattr("housing.server.serve", lambda store, port, open_browser=False: opened.append(open_browser))
    assert cli.main(["--workspace", str(tmp_path)]) == 0 and not opened and "find" in capsys.readouterr().out

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr("sys.stdout", Terminal())
    assert cli.main(["--workspace", str(tmp_path)]) == 0
    assert opened == [True] and (tmp_path / "config.json").exists()


def test_doctor_speaks_plainly_and_keeps_json_for_agents(tmp_path, world, capsys):
    assert cli.main(["--workspace", str(tmp_path / "none"), "doctor"]) == 0
    text = capsys.readouterr().out
    assert "installed and working" in text and "{" not in text and 'goldblum find "Austin, TX"' in text
    assert not (tmp_path / "none").exists()
    find.run_find(Store(tmp_path), ASK)
    cli.main(["--workspace", str(tmp_path), "doctor"])
    text = capsys.readouterr().out
    assert "Austin, TX, 3 apartments" in text and "Broken failed" in text and "Commutes for: Alex, up to date." in text
    cli.main(["--workspace", str(tmp_path), "doctor", "--json"])
    report = json.loads(capsys.readouterr().out)
    assert report["bundled_skills"] and report["search"]["homes"] == 3 and report["next"] == "goldblum"


@pytest.fixture
def server(tmp_path):
    save_config(tmp_path, default_config())
    running = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, store=Store(tmp_path), lock=threading.Lock()))
    threading.Thread(target=running.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{running.server_port}"
    running.shutdown()
    running.server_close()


def post(url, value, **headers):
    return json.load(urlopen(Request(url, data=json.dumps(value).encode(), headers={"Content-Type": "application/json", **headers})))


def test_the_interface_can_start_a_search_and_follow_it(server, world, monkeypatch):
    gate = threading.Event()
    original = cli.collect
    monkeypatch.setattr(cli, "collect", lambda *a, **k: gate.wait(5) and original(*a, **k))
    assert json.load(urlopen(server + "/api/find/status"))["running"] is False
    with pytest.raises(HTTPError) as refused:
        post(server + "/api/find", ASK, Origin="https://untrusted.example")
    assert refused.value.code == 403
    assert post(server + "/api/find", ASK)["running"] is True
    with pytest.raises(HTTPError) as busy:
        post(server + "/api/find", ASK)
    assert busy.value.code == 409
    gate.set()
    for _ in range(200):
        status = json.load(urlopen(server + "/api/find/status"))
        if not status["running"]:
            break
        time.sleep(0.02)
    assert status["error"] is None and status["result"]["counts"]["passing"] == 2
    assert [s["status"] for s in status["stages"]] == ["done", "done", "warning", "done", "done", "skipped", "done"]
    post(server + "/api/find", {"city": "Denver"})  # The lock is free again; the refusal arrives through the status.
    for _ in range(200):
        status = json.load(urlopen(server + "/api/find/status"))
        if not status["running"]:
            break
        time.sleep(0.02)
    assert "already holds a search" in status["error"] and status["result"] is None


def test_reach_is_fetched_once_thinned_and_local_only(server, tmp_path, monkeypatch):
    urls = []

    def get(url):
        urls.append(url)
        if "one-to-all" in url:
            return {"all": [{"place": {"lat": 30.27, "lon": -97.74}, "duration": 9}, {"place": {"lat": 30.27001, "lon": -97.74001}, "duration": 6.2},
                            {"place": {"lat": 30.29, "lon": -97.74}, "duration": 12}, {"place": {}, "duration": 1}]}
        return [{"duration": 600} if i % 2 else {} for i in range(url.count(";") - 1)]

    monkeypatch.setattr(reach, "_get", get)
    config = load_config(tmp_path)
    config.update(city="Austin, TX", timezone="America/Chicago")
    work = {"id": "work", "lat": 30.2657, "lon": -97.7488, "days_per_week": 5}
    config["people"] = [{"id": "alex", "name": "Alex", "modes": ["walk", "transit"], "max_minutes": 35, "destinations": [work]},
                        {"id": "sam", "modes": ["bike"], "destinations": [work]}]
    save_config(tmp_path, config)
    json.load(urlopen(server + "/api/state"))
    assert urls == []
    with pytest.raises(HTTPError) as refused:
        urlopen(Request(server + "/api/reach", headers={"Sec-Fetch-Site": "cross-site"}))
    assert refused.value.code == 403 and urls == []
    alex, sam = json.load(urlopen(server + "/api/reach"))["people"]
    assert alex["stops"] == [[30.2657, -97.7488, 0], [30.27001, -97.74001, 7], [30.29, -97.74, 12]]
    assert (alex["id"], alex["name"], alex["cap"], alex["mode"], alex["dest"]) == ("alex", "Alex", 35, "transit", [30.2657, -97.7488])
    assert sam["kind"] == "grid" and sam["cap"] is None and len(sam["stops"]) > 100 and sam["stops"][5][2] == 10
    assert all(url.count(";") <= 128 for url in urls)
    count = len(urls)
    json.load(urlopen(server + "/api/reach"))
    assert len(urls) == count
    config["routing"] = {"engine": "r5r"}
    save_config(tmp_path, config)
    with pytest.raises(HTTPError) as local_only:
        urlopen(server + "/api/reach")
    assert local_only.value.code == 400 and len(urls) == count


def test_commutes_are_timed_on_an_ordinary_tuesday():
    from datetime import date
    config = {"timezone": "America/Chicago", "routing": {"date": "2026-12-15"}}
    assert reach.commute_date(config, date(2026, 12, 14)) == "2026-12-15"
    assert reach.commute_date(config, date(2026, 12, 16)) == "2027-01-05"
    assert reach.commute_date({}, date(2027, 3, 2)) == "2027-03-09"


def test_a_known_trip_over_its_cap_rules_a_home_out_even_when_another_is_unknown():
    from housing.search import assess
    assert assess({}, {}, {"complete": False, "over_cap_count": 1})["excluded"] == ["commute"]
    assert assess({}, {}, {"complete": False, "over_cap_count": 0})["needs_check"] == ["commute"]


def test_income_limited_homes_come_after_open_ones_unless_asked_for(tmp_path, world):
    world["homes"][:] = [
        {"id": "limited", "title": "Limited", "address": "8 Invented St, Austin, TX", "rent": 1500, "bedrooms": 3, "bathrooms": 2,
         "lat": 30.30, "lon": -97.74, "amenities": ["Income-restricted"]},
        {"id": "room", "title": "Room", "address": "9 Invented St, Austin, TX", "rent": None, "bedrooms": 3, "bathrooms": 2,
         "lat": 30.30, "lon": -97.74, "amenities": ["Room in a shared home"]},
        dict(HOMES[0])]
    store = Store(tmp_path)

    def order(**more):
        result = find.run_find(store, {**ASK, **more})
        return [r["id"] for r in result["top"]], result

    ids, result = order()
    assert ids == ["fake:near", "fake:limited", "fake:room"]
    assert "Income limits: only for renters who qualify" in find.table(result) and "One room, not the whole home" in find.table(result)
    assert result["top"][1]["warnings"][0].startswith("Income limits")
    assert order(income_restricted="include")[0][0] == "fake:limited"
    assert load_config(tmp_path)["search"]["income_restricted"] == "include"
    ids, result = order(income_restricted="exclude")
    assert "fake:limited" not in ids and (result["counts"]["passing"], result["counts"]["to_check"]) == (1, 1)  # The room gives no rent.
    cli.setup(store, "Austin, TX", {"min_bedrooms": 3})  # The app's form does not send the choice.
    assert load_config(tmp_path)["search"]["income_restricted"] == "exclude"
    with pytest.raises(ValueError, match="include, flag or exclude"):
        order(income_restricted="maybe")


def _timed(asked, minutes):
    return {"results": [{"listing_id": row["id"], "person_id": "alex", "destination_id": "work", "mode": mode, "outbound_minutes": value, "return_minutes": value,
                         "roundtrip_valid": value is not None, "available": value is not None, "unavailable_reason": None if value is not None else "routing_request_failed"}
                        for row in asked for mode, value in minutes.items()], "warnings": []}


@pytest.fixture
def commuter(tmp_path, monkeypatch):
    """Three homes, one person with transit or bike and a 35 minute cap, and a router that can be told what to answer."""
    store = Store(tmp_path)
    config = default_config("Austin, TX")
    config["people"] = [{"id": "alex", "name": "Alex", "modes": ["transit", "bike"], "max_minutes": 35,
                         "destinations": [{"id": "work", "name": "Work", "lat": 30.2, "lon": -97.7, "days_per_week": 5}]}]
    save_config(tmp_path, config)
    store.import_rows(rows([{"id": str(n), "address": f"{n} Invented St, Austin, TX", "rent": 1000, "bedrooms": 1, "lat": 30.3 + n / 100, "lon": -97.7} for n in range(3)]))
    router = {"minutes": {"transit": 22.0, "bike": 55.0}, "asked": []}

    def compute(asked, config, *_, **__):
        router["asked"].append(len(asked))
        if router["minutes"] is None:
            raise routing.RoutingError("commute times are unavailable right now: router.example did not answer (HTTP 503)")
        return {**_timed(asked, router["minutes"]), "config_fingerprint": routing.config_fingerprint(config),
                "preference_fingerprint": routing._preference_fingerprint(config)}

    monkeypatch.setattr(routing, "compute_routes", compute)
    return store, router


def test_a_failed_lookup_is_unknown_and_is_asked_again(commuter):
    store, router = commuter
    router["minutes"] = {"transit": None, "bike": 55.0}
    cli.route(store, only_new=True)
    value = cli.state(store)
    assert find.tally(find.home_rows(value)) == {"homes": 3, "passing": 0, "to_check": 0, "untimed": 3}
    assert "did not answer for 3 apartments" in value["commute_problem"]
    config = load_config(store.workspace)
    save_config(store.workspace, {**config, "search": {**config["search"], "max_rent": 900}})
    assert cli.state(store)["commute_problem"] is None  # Homes over the rent limit are not worth a warning.
    save_config(store.workspace, config)
    router["minutes"] = {"transit": 22.0, "bike": 55.0}
    cli.route(store, only_new=True)
    value = cli.state(store)
    assert find.tally(find.home_rows(value)) == {"homes": 3, "passing": 3, "to_check": 0, "untimed": 0} and value["commute_problem"] is None
    cli.route(store, only_new=True)
    assert router["asked"] == [3, 3]  # Nothing is asked twice once it is known.


@pytest.mark.parametrize("only_new", [True, False])
def test_a_run_that_fails_half_way_keeps_the_times_it_already_had(commuter, monkeypatch, only_new):
    store, router = commuter
    router["minutes"] = {"transit": 22.0, "bike": None}
    cli.route(store)
    router["minutes"] = {"transit": None, "bike": None}
    limit = "6 commute legs could not be timed (reached today's limit of 700 requests). The rest are saved."
    asked = routing.compute_routes
    monkeypatch.setattr(routing, "compute_routes", lambda *a, **k: {**asked(*a, **k), "warnings": [limit]})
    saved = cli.route(store, only_new=only_new)
    assert router["asked"] == [3, 3]
    assert {r["mode"]: r["outbound_minutes"] for r in saved["results"]} == {"transit": 22.0, "bike": None}
    assert saved["summary"]["available_roundtrips"] == 3
    assert find.tally(find.home_rows(cli.state(store)))["passing"] == 3
    store.import_rows(rows([{"id": "new", "address": "9 Invented St, Austin, TX", "rent": 1000, "bedrooms": 1, "lat": 30.4, "lon": -97.7}]))
    cli.route(store, only_new=only_new)
    assert cli.state(store)["commute_problem"].startswith("Today’s commute lookups ran out with 1 apartment still to time")


def test_a_home_seen_on_one_more_site_keeps_its_commute_and_its_facts(commuter):
    store, router = commuter
    cli.route(store, only_new=True)
    asked = sum(router["asked"])
    first = {"address": "8 Elsewhere Ln, Austin, TX", "unit": "2", "rent": 1010, "bedrooms": 1, "lat": 30.35, "lon": -97.7, "grain": "unit"}
    store.import_rows(rows([{**first, "id": "one", "source": "zillow", "bathrooms": 1}]))
    cli.route(store, only_new=True)
    assert sum(router["asked"]) == asked + 1
    store.import_rows(rows([{**first, "id": "two", "source": "realtor", "lat": 30.3501},  # eleven metres away
                            {**first, "id": "far", "unit": "9", "source": "zumper", "lat": 30.36}]))
    value = cli.state(store)
    trips = {row["listing_id"]: row["complete"] for row in value["rankings"]}
    assert (trips["zillow:one"], trips["realtor:two"], trips["zumper:far"]) == (True, True, False)
    assert next(row for row in value["listings"] if row["id"] == "realtor:two")["bathrooms"] == 1
    assert next(row for row in value["listings"] if row["id"] == "zumper:far")["bathrooms"] is None
    cli.route(store, only_new=True)
    assert sum(router["asked"]) == asked + 2  # only the home nobody had timed
    assert next(row for row in store.listings() if row["id"] == "realtor:two")["bathrooms"] is None  # what the site said stays as it was


def test_a_total_outage_passes_nothing_and_is_still_explained_after_a_reload(commuter):
    store, router = commuter
    router["minutes"] = None
    with pytest.raises(routing.RoutingError):
        cli.route(store, only_new=True)
    value = cli.state(Store(store.workspace))
    assert value["search_summary"]["matching"] == 0 and value["search_summary"]["untimed"] == 3
    assert "HTTP 503" in value["commute_problem"]
    assert not any(item["passes"] or item["tier"] in ("contact_now", "strong_next") for item in value["scored"])
    router["minutes"] = {"transit": 22.0, "bike": 55.0}
    cli.route(store)
    assert cli.state(store)["commute_problem"] is None


def test_a_slow_run_does_not_overwrite_the_commutes_of_a_changed_search(commuter, monkeypatch):
    store, router = commuter
    slow = routing.compute_routes

    def changed_meanwhile(asked, config, *a, **k):
        fresh = load_config(store.workspace)
        fresh["people"][0]["destinations"][0]["lat"] = 30.25
        save_config(store.workspace, fresh)
        monkeypatch.setattr(routing, "compute_routes", slow)
        cli.route(store)
        return slow(asked, config, *a, **k)

    monkeypatch.setattr(routing, "compute_routes", changed_meanwhile)
    result = cli.route(store)
    assert result["saved"] is False and "changed while" in result["warnings"][-1]
    assert cli.state(store)["routes"].get("status") != "stale" and find.tally(find.home_rows(cli.state(store)))["passing"] == 3


def test_homes_without_a_time_rank_below_timed_ones_and_never_pass(commuter):
    store, _ = commuter
    cli.route(store, only_new=True)
    store.import_rows(rows([{"id": "bargain", "address": "Austin, TX", "title": "Cheap", "rent": 400, "bedrooms": 1, "bathrooms": 2, "sqft": 900}]))
    ranked = find.home_rows(cli.state(store))
    assert ranked[-1]["id"] == "fake:bargain" and ranked[-1]["untimed"] and not ranked[-1]["passes"]


def test_only_people_whose_workplace_was_found_share_the_rent(tmp_path, world, monkeypatch):
    store, real = Store(tmp_path), find.locate

    def locate(place, *a):
        if "Nowhere" in place:
            raise ValueError("No match for that address")
        return real(place, *a)

    monkeypatch.setattr(find, "locate", locate)
    find.run_find(store, {"city": "Austin, TX", "beds": 1, "budget": 1500, "work": ["Alex: 500 W 2nd St, 35 min, transit"]})
    with pytest.raises(find.NeedsAnswer):
        find.run_find(store, {"work": ["Kim: Nowhere Plaza, 30 min, transit"]})
    search = load_config(tmp_path)["search"]
    assert search["residents"] == 1 and search["max_rent"] == 1500
    assert find.run_find(store, {})["search"]["max_rent"] == 1500


def test_the_first_form_can_set_and_clear_a_move_in_date(tmp_path, world):
    store = Store(tmp_path)
    late = {"id": "late", "address": "4 Invented St, Austin, TX", "rent": 2000, "bedrooms": 3, "bathrooms": 2, "available_date": "2027-08-01", "lat": 30.3, "lon": -97.74}
    world["homes"] = [HOMES[0], late]
    result = find.run_find(store, {**ASK, "move_in": "2027-01-31"})
    assert "fake:late" not in {r["id"] for r in result["top"]}
    assert "move_in_date" not in {k for k, v in find.run_find(store, {"move_in": ""})["search"].items() if v}


def test_a_real_router_that_goes_down_and_comes_back(tmp_path, monkeypatch):
    """The whole path against a local MOTIS stand-in: bike times are cached without a date, so only transit fails."""
    router = {"down": False, "requests": 0}

    class Motis(BaseHTTPRequestHandler):
        def do_POST(self):
            router["requests"] += 1
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            answer = ({"street_durations": [None] * len(body["many"]), "transit_durations": [[{"duration": 1320}]] * len(body["many"])}
                      if "intermodal" in self.path else [{"duration": 3300}] * len(body["many"]))
            self.send_response(503 if router["down"] else 200)
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Motis)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr("housing.matrix._sleep", lambda seconds: None)
    store, config = Store(tmp_path), default_config("Austin, TX")
    config["people"] = [{"id": "alex", "name": "Alex", "modes": ["transit", "bike"], "max_minutes": 35,
                         "destinations": [{"id": "work", "name": "Work", "lat": 30.2, "lon": -97.7, "days_per_week": 5}]}]
    config["routing"] = {"engine": "motis", "motis_url": f"http://127.0.0.1:{server.server_port}/api/v1/plan", "date": "2027-01-05"}
    save_config(tmp_path, config)
    store.import_rows(rows([{"id": "a", "rent": 1000, "bedrooms": 1, "lat": 30.3, "lon": -97.7}]))

    def standing():
        cli.route(store, only_new=True)
        person = cli.state(store)["rankings"][0]["people"][0]
        return person["status"], person["best_mode"]

    try:
        assert standing() == ("timed", "transit")
        config["routing"]["date"] = "2027-01-12"
        save_config(tmp_path, config)
        router["down"] = True
        assert standing() == ("unknown", None) and standing() == ("unknown", None)
        router["down"] = False
        assert standing() == ("timed", "transit")
        asked = router["requests"]
        assert standing() == ("timed", "transit") and router["requests"] == asked
    finally:
        server.shutdown()
        server.server_close()


def test_prepare_saves_the_search_and_reads_no_rental_site(tmp_path, world, monkeypatch):
    monkeypatch.setattr(find.cli, "collect", lambda *a, **k: pytest.fail("a rental site was read"))
    store = Store(tmp_path)
    ask = {"city": "Austin, TX", "budget": 1100, "people": 3, "work": ["Alex: 30.2672,-97.7431, 35 min, transit", "Sam: Nowhere Hall, 25 min, bike"]}
    monkeypatch.setattr(find, "locate", lambda place, *a, real=find.locate: real(place, *a) if place[0].isdigit() else (_ for _ in ()).throw(ValueError("not found")))
    result = find.run_find(store, ask, prepare=True)
    assert result["prepared"] and result["workplaces"][0]["name"] == "Alex" and result["sites"]
    saved = load_config(tmp_path)
    assert saved["filled_by_agent"] is True and saved["search"]["max_rent"] == 3300
    # Someone whose place was not found stays on the form with what was typed
    assert saved["not_placed"] == [{"name": "Sam", "place": "Nowhere Hall", "minutes": 25, "modes": ["bike"], "why": "not found"}]


def test_the_plug_in_and_the_package_carry_one_version():
    root = Path(__file__).resolve().parents[1]
    plugin = json.loads((root / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    assert plugin["version"] == housing.__version__
    skill = (root / "skills/apartments/SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: apartments\n")


def test_every_count_is_the_same_number(tmp_path, world):
    world["homes"].append({"id": "norent", "title": "Quiet Place", "address": "Austin, TX", "bedrooms": 3, "bathrooms": 2, "lat": 30.31, "lon": -97.74})
    store = Store(tmp_path)
    counts = find.run_find(store, ASK)["counts"]
    value, search = cli.state(store), cli.doctor(tmp_path)["search"]
    assert (counts["passing"], counts["to_check"]) == (2, 1)
    assert (search["passing"], search["to_check"], search["homes"]) == (2, 1, 4)
    assert (value["search_summary"]["matching"], value["search_summary"]["to_check"]) == (2, 1)


def test_an_ad_that_gives_only_an_area_is_marked_and_ranks_after_real_addresses(tmp_path, world):
    world["homes"][:] = [{**HOMES[0], "id": "area", "address": "Austin, TX", "rent": 1500}, dict(HOMES[0])]
    result = find.run_find(Store(tmp_path), ASK)
    assert [(r["id"], r["approximate"], r["passes"]) for r in result["top"]] == [("fake:near", False, True), ("fake:area", True, True)]
    assert "commutes are approximate" in find.table(result)


def test_someone_who_works_from_home_keeps_their_name(tmp_path, world):
    store = Store(tmp_path)
    find.run_find(store, {**ASK, "people": None, "budget": 1000, "work": ["Jo: works from home", "Alex: 500 W 2nd St, 35 min"]}, prepare=True)
    config = load_config(tmp_path)
    assert config["at_home"] == ["Jo"] and [p["name"] for p in config["people"]] == ["Alex"] and config["search"]["residents"] >= 2
    find.run_find(store, {"work": ["Jo: 500 W 2nd St", "Alex: home"]}, prepare=True)  # They swapped.
    config = load_config(tmp_path)
    assert config["at_home"] == ["Alex"] and [p["name"] for p in config["people"]] == ["Jo"]


@pytest.mark.parametrize("place, match, label", [
    ("500 W 2nd St", "500 W 2ND ST, AUSTIN, TX", "500 W 2ND ST, AUSTIN, TX"),
    ("UT Austin", "Allandale, Austin", "UT Austin (the map calls this spot Allandale)"),
    ("Texas State Capitol", "Texas State Capitol, 1100, Congress Avenue, Downtown, Austin", "Texas State Capitol, 1100 Congress Avenue"),
    ("University of Texas at Austin", "University of Texas at Austin, 1, Allandale, Austin, Travis County", "University of Texas at Austin"),
])
def test_a_place_keeps_the_name_it_was_given(place, match, label):
    assert find.match_label(place, match, "Austin, TX") == label


AD = """<html><head><meta property="og:image" content="https://images.craigslist.org/00A0A_first_0CI0t2_600x450.jpg"></head><body>
<span id="titletextonly">Two bed</span><div id="map" data-latitude="30.30" data-longitude="-97.74" data-accuracy="{accuracy}"></div>
<div class="mapaddress">{address}</div><p class="mapaddress"><small>(<a href="https://maps.google.com/">google map</a>)</small></p>
<a class="thumb" href="https://images.craigslist.org/00B0B_second_0CI0t2_600x450.jpg"></a></body></html>"""


@pytest.fixture
def craigslist(tmp_path, world, monkeypatch):
    """The world's one working source is Craigslist, whose results give no address, and its ads can be opened."""
    from housing import collectors, recheck
    site = {"opened": [], "pages": {}, "pauses": []}
    world["homes"][:] = [{"id": key, "title": f"Home {key}", "address": "Austin, TX", "rent": rent, "bedrooms": 3, "bathrooms": 2, "lat": lat, "lon": -97.74,
                          "url": f"https://austin.craigslist.org/{key}.html"} for key, rent, lat in (("one", 2700, 30.30), ("two", 2800, 30.31), ("far", 2500, 30.45), ("dear", 3600, 30.30))]
    sources = [{"id": "fake", "name": "Craigslist Austin", "adapter": "craigslist", "url": "https://www.craigslist.org/x", "enabled": True, "catalog_source": True,
                "permission_note": "test", "max_pages": 1, "max_listings": 50, "search": {}}]
    monkeypatch.setattr("housing.sources.default_sources", lambda city, search=None: json.loads(json.dumps(sources)))
    monkeypatch.setattr(collectors, "_sleep", site["pauses"].append)
    monkeypatch.setattr(collectors, "_robots_permission", lambda *a: (True, "", 0, 0.0))

    def fetch(url, timeout, **_):
        key = url.rsplit("/", 1)[1].removesuffix(".html")
        site["opened"].append(key)
        status, body = site["pages"].get(key, (200, AD.format(accuracy=22, address="78702")))
        return collectors._Fetch(status, url, body.encode(), "text/html", "")

    monkeypatch.setattr(collectors, "_fetch_url", fetch)
    site["store"], site["pause"] = Store(tmp_path), recheck.AD_PAUSE
    return site


def test_craigslist_ads_that_fit_are_opened_once_for_their_photo_and_address(craigslist):
    store = craigslist["store"]
    craigslist["pages"]["two"] = (200, AD.format(accuracy=10, address="5210 Invented Drive"))
    top = {r["id"]: r for r in find.run_find(store, ASK)["top"]}
    assert sorted(craigslist["opened"]) == ["one", "two"]  # Never one that is ruled out.
    assert craigslist["pauses"] and min(craigslist["pauses"]) >= craigslist["pause"]
    rows = {row["id"]: row for row in store.listings()}
    assert rows["fake:two"]["address"] == "5210 Invented Drive, Austin, TX" and rows["fake:one"]["address"] == "Austin, TX 78702"
    assert rows["fake:two"]["photo_url"] == "https://images.craigslist.org/00A0A_first_0CI0t2_600x450.jpg"
    assert list(top) == ["fake:two", "fake:one"] and [r["approximate"] for r in top.values()] == [False, True]
    assert "gives no street address" in top["fake:one"]["approximate_reason"]
    find.run_find(store, {})
    assert len(craigslist["opened"]) == 2 and store.listings() == [*rows.values()]  # A new sighting doesn't hide what the ad said.
    assert {row["change"]["kind"] for row in store.review_listings()} == {"new"}


def test_reading_ads_stops_at_the_first_refusal(craigslist):
    craigslist["pages"].update(one=(403, "no"), two=(403, "no"))
    result = find.run_find(craigslist["store"], ASK)
    assert len(craigslist["opened"]) == 1 and any("Craigslist refused (HTTP 403)" in p for p in result["problems"])
    assert result["counts"]["passing"] == 2 and "search results don’t show a street address" in result["top"][0]["approximate_reason"]


def test_an_ad_that_is_gone_leaves_the_list(craigslist):
    craigslist["pages"]["one"] = (410, "")
    assert [r["id"] for r in find.run_find(craigslist["store"], ASK)["top"]] == ["fake:two"]


def test_a_pin_far_from_its_address_is_still_approximate(craigslist):
    craigslist["pages"]["one"] = (200, AD.format(accuracy=22, address="12 Invented Drive"))
    find.run_find(craigslist["store"], ASK)
    assert {s["listing_id"]: s["approximate"] for s in cli.state(craigslist["store"])["scored"]}["fake:one"] == "loose_pin"
