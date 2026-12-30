"""The app's own page: its arithmetic matches Python's, and what it asks the server for exists."""
import copy
from functools import partial
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from housing import find
from housing.cli import seed_demo, state
from housing.collectors import PARSABLE_ADAPTERS
from housing.config import default_config, save_config
from housing.ranking import WEIGHT_PRESETS, score_all, shown_minutes
from housing.routing import rank_listings
from housing.server import Handler
from housing.picks import code_of, read_message, save_picks
from housing.share import render_share_html
from housing.store import Store

ROOT = Path(__file__).parents[1]


def cases(store):
    """The demo homes scored by Python after each kind of change a slider makes in the browser."""
    saved = state(store)

    def case(name, *, weights="balanced", caps=None, hour=None, limits=None, unknown=(), limited=(), tag="Income-restricted", broken=None):
        start = copy.deepcopy(saved)
        for row in start["listings"]:
            if row["id"] in limited:
                row["amenities"] = [*(row.get("amenities") or []), tag]
        start["config"]["search"]["value_of_time_per_hour"] = hour
        start["routes"]["results"] = [r for r in start["routes"]["results"] if (r["listing_id"], r["person_id"]) not in unknown]
        for r in start["routes"]["results"]:
            reason = (broken or {}).get((r["listing_id"], r["person_id"], r["mode"])) or (broken or {}).get((r["listing_id"], r["person_id"], "*"))
            if reason:
                r.update(outbound_minutes=None, return_minutes=None, roundtrip_valid=False, unavailable_reason=reason)
        config = start["config"]
        start["rankings"] = rank_listings(start["listings"], config["people"], start["routes"])
        start["scored"] = score_all(start["listings"], config, start["rankings"])
        edited = copy.deepcopy(config)
        edited["search"].update(limits or {})
        for person in edited["people"]:
            person["max_minutes"] = (caps or {}).get(person["id"], person["max_minutes"])
        after = rank_listings(start["listings"], edited["people"], start["routes"])
        weights = WEIGHT_PRESETS[weights] if isinstance(weights, str) else weights
        start.pop("routes")
        standing = {r["listing_id"]: [p["status"] for p in r["people"]] for r in after}
        if broken:
            assert {"timed", "over", "no_trip", "unknown"} <= {s for row in standing.values() for s in row}, standing
        return {"name": name, "standing": standing, "state": start, "weights": weights, "caps": caps or {}, "search": edited["search"],
                "expected": score_all(start["listings"], edited, after, weights=weights)}

    first, second = saved["listings"][0]["id"], saved["listings"][1]["id"]
    failed, none = "routing_request_failed", "route_not_found"
    broken = {(row["id"], person, "transit"): failed for row in saved["listings"][2:9] for person in ("riley", "sam")}
    broken |= {(first, "riley", "*"): none, (second, "sam", "*"): failed}
    return [
        case("as saved"),
        *(case(f"preset {name}", weights=name) for name in WEIGHT_PRESETS),
        case("tight caps", caps={"riley": 18, "morgan": 12, "sam": 25}),
        case("loose caps and a priced hour", caps={"riley": 60, "sam": 75}, hour=15.5),
        case("a lower rent and a floor", limits={"max_rent": 3300, "budget_per_person": 1100, "min_rent": 2400}),
        case("fewer rooms, no dates", limits={"min_bedrooms": 2, "min_bathrooms": 1, "min_sqft": None, "move_in_date": None}),
        case("more rooms, pets, parking, sooner", limits={"min_bedrooms": 4, "min_bathrooms": 2.5, "min_sqft": 1500, "pets_required": True,
                                                          "parking_required": True, "move_in_date": "2027-01-10"}),
        case("no limits but the commute", limits={k: None for k in ("max_rent", "budget_per_person", "min_bedrooms", "min_bathrooms", "min_sqft", "move_in_date")}),
        case("odd weights", weights={"rent": 1, "commute": 7, "bathrooms": 0, "space": 3, "evidence": 10}, hour=40),
        case("income limits", limited={first, second}),
        case("short stays", limited={first, second}, tag="Furnished short stay"),
        case("prices for one bed", limited={first, second}, tag="Price may be per bed"),
        case("income limits left out", limited={first, second}, limits={"income_restricted": "exclude"}),
        case("a busy router, one trip that does not exist", broken=broken),
        case("a busy router and looser caps", caps={"riley": 90, "sam": 12}, broken=broken),
        case("a busy router and tighter caps", caps={"riley": 15, "morgan": 9, "sam": 9}, broken=broken),
        case("one trip unknown", caps={"riley": 10}, unknown={(first, "sam"), (second, "riley"), (second, "sam")}),
    ]


def test_browser_and_python_agree_on_the_demo(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    store = Store(tmp_path / "demo")
    seed_demo(store)
    # Same words, different evidence ages: freeze the clock-dependent part by handing the browser Python's own components.
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases(store)), encoding="utf-8")
    done = subprocess.run([node, "--test", str(ROOT / "tests/app.test.mjs")], capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "GOLDBLUM_CASES": str(path)})
    assert done.returncode == 0, done.stdout[-5000:] + done.stderr[-1000:]


@pytest.fixture
def app(tmp_path):
    store = Store(tmp_path / "workspace")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, store=store, lock=threading.Lock()))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield store, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def post(url, body):
    return json.load(urlopen(Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})))


def until(url, done):
    for _ in range(200):
        status = json.load(urlopen(url + "/api/find/status"))
        if done(status):
            return status
        time.sleep(0.02)
    raise AssertionError(status)


def test_the_page_can_load_everything_it_names(app):
    store, url = app
    seed_demo(store)
    html = urlopen(url).read().decode()
    refs = re.findall(r'(?:src|href)="(/[^"]*)"', html)
    assert {"/app.js", "/rank.js", "/reach.js", "/style.css"} <= set(refs)
    for ref in refs:
        assert urlopen(url + ref).status == 200, ref
    script = (ROOT / "housing/web/app.js").read_text(encoding="utf-8")
    assert not set(re.findall(r'\$\("#([\w-]+)"\)', script)) - set(re.findall(r'id="([\w-]+)"', html))
    current = json.load(urlopen(url + "/api/state"))
    assert current["routes"]["status"] == "success" and "results" not in current["routes"] and current["rankings"]


def test_every_adapter_offered_exists_and_the_free_services_are_credited():
    html = (ROOT / "housing/web/index.html").read_text(encoding="utf-8")
    picker = html[html.index('id="src-adapter"'):]
    offered = set(re.findall(r'<option value="(\w+)"', picker[:picker.index("</select>")]))
    assert {"apartmentlist", "rentable", "affordablehousing", "rightmove", "kijiji"} <= offered
    assert offered - {"assisted"} <= set(PARSABLE_ADAPTERS)
    assert 'href="https://transitous.org/sources/"' in html and 'href="https://www.openstreetmap.org/copyright"' in html


def test_a_running_search_shows_matched_workplaces_and_can_be_stopped(app, monkeypatch):
    store, url = app
    save_config(store.workspace, default_config())
    monkeypatch.setattr(find, "locate", lambda place, *_: {"lat": 30.26, "lon": -97.75, "matched": f"{place}, AUSTIN, TX", "provider": "test"})

    def gather(store, progress, *_):
        while True:  # A search only a person ends
            progress("collect", "running", "Craigslist: 10 homes")
            time.sleep(0.01)

    monkeypatch.setattr(find, "gather", gather)
    monkeypatch.setattr(find, "has_timetable", lambda *_: True)
    post(url + "/api/find", {"city": "Austin, TX", "beds": 2, "people": 2, "work": ["Alex: 500 W 2nd St, 40 min, transit or bike"]})
    status = until(url, lambda s: s["stage"] == "collect")
    assert status["workplaces"] == [{"name": "Alex", "place": "500 W 2nd St", "matched": "500 W 2nd St, AUSTIN, TX", "lat": 30.26, "lon": -97.75, "cap": 40, "modes": ["transit", "bike", "walk"]}]
    post(url + "/api/find/stop", {})
    status = until(url, lambda s: not s["running"])
    assert status["error"].startswith("Stopped") and status["result"] is None
    assert post(url + "/api/config", json.load(urlopen(url + "/api/state"))["config"])["saved"]  # The lock is free again.


def test_a_source_can_be_switched_off_and_stays_off(app):
    store, url = app
    save_config(store.workspace, default_config())
    post(url + "/api/setup", {"city": "Austin, TX", "search": {}})

    def on():
        return {s["adapter"] for s in json.load(urlopen(url + "/api/state"))["config"]["sources"] if s["enabled"]}

    assert "rentable" in on()
    assert post(url + "/api/sources/switch", {"id": "rentable-austin-tx", "enabled": False})["source"]["enabled"] is False
    assert "rentable" not in on()
    post(url + "/api/setup", {"city": "Austin, TX", "search": {"min_bedrooms": 2}})  # Every refresh saves the search again.
    assert "rentable" not in on()
    post(url + "/api/sources/switch", {"id": "rentable-austin-tx", "enabled": True})
    assert "rentable" in on()
    for wrong in ({"id": "nobody", "enabled": True}, {"id": "rentable-austin-tx", "enabled": "yes"}):
        with pytest.raises(HTTPError):
            post(url + "/api/sources/switch", wrong)


def test_share_page_shows_one_row_per_home_with_its_other_sites(tmp_path):
    store = Store(tmp_path / "demo")
    seed_demo(store)
    current = state(store)
    html = render_share_html(current["listings"], current["config"], current["rankings"])
    assert html.count("<h2>Printing House Loft") == 1 and "3 Bed Loft Near the Loop" not in html
    assert "Also on example-portal $3,750, example-craigslist $3,690" in html
    assert "On a bad day: Person 1 46" in html
    assert html.count("Check this price") == 1  # Said once, in full


def test_a_shared_file_says_what_it_leaves_out(tmp_path):
    store = Store(tmp_path / "demo")
    seed_demo(store)
    store.annotate(state(store)["scored"][0]["listing_id"], "shortlist", "Ask about the boiler")
    current = state(store)
    args = current["listings"], current["config"], current["rankings"]
    without, included = render_share_html(*args), render_share_html(*args, include_notes=True)
    assert "so are private notes" in without and "boiler" not in without
    assert "so are private notes" not in included and "Where everyone works is left out." in included and "boiler" in included
    assert "Riley" not in without and "Riley" in render_share_html(*args, include_names=True)


def test_a_roommates_picks_come_back_from_the_shared_page(tmp_path):
    store = Store(tmp_path / "demo")
    seed_demo(store)
    current = state(store)
    page = render_share_html(current["listings"], current["config"], current["rankings"])
    code = re.search(r'data-code="([0-9a-f]{6})" data-name="Skyline 3BR"', page)[1]
    message = f"see below!\nPriya’s picks\n- Skyline 3BR, $1,180 [{code}]\n- Gone, $900 [ffffff]\n\nsam's picks\n"
    saved = [save_picks(store, name, codes) for name, codes in read_message(message)]
    assert saved == [{"name": "Priya", "likes": 1, "not_found": 1}, {"name": "Sam", "likes": 0, "not_found": 0}]  # "sam" replaces Sam
    current = state(store)
    assert current["picks"]["Priya"] == ["example-appfolio:loop-2207"] and current["picks"]["Sam"] == []
    page = render_share_html(current["listings"], current["config"], current["rankings"], picks=current["picks"])
    assert "Liked by Morgan, Priya" in page
    with pytest.raises(ValueError, match="picks from the shared page"):
        read_message("hey what about this one")


def test_picks_read_from_a_file_keep_their_curly_quotes(tmp_path):
    seed_demo(Store(tmp_path / "s"))
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}  # What a Windows console uses.
    done = subprocess.run([sys.executable, "-c", "import sys; from housing.cli import main; sys.exit(main())", "--workspace", str(tmp_path / "s"), "picks", "-"], cwd=ROOT, env=env,
                          input="Zoë’s picks\n- Loft [ffffff]\n".encode(), capture_output=True)
    assert json.loads(done.stdout)["saved"] == [{"name": "Zoë", "likes": 0, "not_found": 1}], done.stderr


def test_the_shared_page_cannot_be_broken_by_an_ad(tmp_path):
    rows = [{"id": "x:1", "source": "x", "title": "</script><img src=x onerror=alert(1)>", "address": '1 "A" St', "url": "javascript:alert(1)", "rent": 900}]
    page = render_share_html(rows, {"city": "</script><b>"}, [], picks={"</script><i>": ["x:1"]})
    assert "<img src=x" not in page and "javascript:alert" not in page and "<i>" not in page.split('id="data">')[1]
    assert page.count("</script>") == 2


def test_the_first_form_asks_for_an_optional_move_in_date():
    html = (ROOT / "housing/web/index.html").read_text(encoding="utf-8")
    form = html[html.index('id="start-form"'):html.index("</form>", html.index('id="start-form"'))]
    assert 'id="start-move-in" type="date">' in form and "Move in by (optional)" in form


def card(page, name):
    return page[page.index(f'data-name="{name}"'):].split("</article>")[0]


def test_the_shared_page_says_which_apartments_miss_a_limit_and_by_how_much(tmp_path):
    store = Store(tmp_path / "demo")
    seed_demo(store)
    current = state(store)
    args = current["listings"], current["config"], current["rankings"]
    page = render_share_html(*args)
    assert '<p class="over">$360 each over the rent limit</p>' in card(page, "New-Build 3BR")
    assert '<p class="over">$27 each over the rent limit</p>' in card(page, "Vintage Classic Six")
    assert 'data-band="over"' in card(page, "Greystone Floor-Through") and 'class="over"' not in card(page, "Greystone Floor-Through")
    assert '<p class="over">$30 each over the rent limit</p>' in card(page, "Skyline 3BR")  # $1,330 a month, whatever its free month averages out to.
    by_id = {str(item["listing_id"]): item for item in current["scored"]}
    # Every card on the page that breaks a limit says so in red, and the line at the top counts them.
    missing = [part for part in page.split('<article class="card"')[1:] if 'class="over"' in part or 'data-band="over"' in part]
    assert missing and f"{len(missing)} miss a limit, marked in red." in page
    assert any(not item["eligible"] for item in by_id.values())
    # The other limits are said in words too.
    search = {"max_rent": None, "min_rent": 6000, "min_bedrooms": 4, "min_bathrooms": 2.5, "min_sqft": 1600, "pets_required": True, "parking_required": True, "move_in_date": "2020-01-01"}
    strict = render_share_html(args[0], {**args[1], "search": {**args[1]["search"], **search}}, args[2], picks={"Priya": [row["id"] for row in args[0]]})
    for words in ("each under the lowest rent asked for", "3 bed, 4 asked for", "2 bath, 2.5 asked for", "sq ft smaller than asked for", "No parking", "No pets", "Not free until"):
        assert words in strict, words


def test_the_shared_page_lists_apartments_inside_every_limit_before_near_misses(tmp_path):
    store = Store(tmp_path / "demo")
    seed_demo(store)
    for row in state(store)["listings"]:
        store.update_pipeline(row["id"], stage="found")
        store.annotate(row["id"], "none", "")
    current = state(store)
    page = render_share_html(current["listings"], current["config"], current["rankings"])
    missed = ['class="over"' in part or 'data-band="over"' in part for part in page.split('<article class="card"')[1:]]
    assert True in missed and missed == sorted(missed)


def test_a_saved_apartment_is_always_on_the_shared_page(tmp_path):
    store = Store(tmp_path / "demo")
    seed_demo(store)
    config = json.loads(json.dumps(state(store)["config"]))
    for person in config["people"]:  # Every commute is now far past its limit, and every rent far above it.
        person["max_minutes"] = 5
    config["search"].update(max_rent=500, budget_per_person=None)
    save_config(store.workspace, config)
    for row in state(store)["listings"]:
        store.update_pipeline(row["id"], stage="found")
        store.annotate(row["id"], "none", "")
    current = state(store)
    low = [item["listing_id"] for item in current["scored"] if item["tier"] == "ruled_out" and item["group_lead"] == item["listing_id"]]
    assert len(low) > 3
    draw = lambda **more: render_share_html(state(store)["listings"], state(store)["config"], state(store)["rankings"], **more)  # noqa: E731
    codes = [f'data-code="{code_of(ident)}"' for ident in low]
    assert not any(code in draw() for code in codes)
    for ident in low[:3]:
        store.annotate(ident, "shortlist", "")
    store.update_pipeline(low[0], live_status="unavailable")
    page = draw(max_items=1)  # The cut to a short list never takes a saved one either.
    cards = {code: next(part for part in page.split('<article class="card"')[1:] if code in part) for code in codes[:3]}
    assert all('class="over"' in part and 'data-band="over"' in part and "over the rent limit" in part for part in cards.values())
    assert "The listing is gone" in cards[codes[0]] and "The listing is gone" not in cards[codes[1]]
    store.annotate(low[1], "rejected", "")  # Taken off by hand, so it goes.
    assert codes[1] not in draw()


def test_a_trip_just_past_its_limit_is_rounded_up_on_every_page(tmp_path):
    assert [shown_minutes(30.2, 30), shown_minutes(30.04, 30), shown_minutes(30.0, 30), shown_minutes(29.6, 30), shown_minutes(30.2)] == [31, 31, 30, 30, 30]
    store = Store(tmp_path / "demo")
    seed_demo(store)
    value = json.loads(json.dumps(state(store)))
    ranking = value["rankings"][0]
    person = ranking["people"][0]
    person.update(worst_leg_minutes=30.04, max_minutes=30, over_cap=True, status="over", complete=True)
    ranking.update(over_cap_count=1, over_cap_people=[person["person_id"]], complete=True)
    value["scored"] = score_all(value["listings"], value["config"], value["rankings"])
    row = next(r for r in find.home_rows(value) if r["id"] == ranking["listing_id"])
    assert row["commutes"][0]["minutes"] == 31 and any("(31 min)" in text for text in row["warnings"])
    store.annotate(ranking["listing_id"], "shortlist", "")
    page = render_share_html(state(store)["listings"], value["config"], value["rankings"])
    assert "<b>31 min</b>, limit 30" in page and "<b>30 min</b>, limit 30" not in page


def test_the_shared_page_carries_the_senders_date_in_the_evening(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    class Evening(datetime):
        @classmethod
        def now(cls, tz=None):  # 9 pm in Chicago on the 27th, which is already the 28th in UTC
            here = datetime(2026, 12, 27, 21, 0, tzinfo=timezone(timedelta(hours=-6)))
            return here.astimezone(tz) if tz else here.replace(tzinfo=None)

    monkeypatch.setattr("housing.share.datetime", Evening)
    assert "Updated December 27" in render_share_html([], {"city": "Chicago"}, [])
