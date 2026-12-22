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
import threading
import time
from urllib.request import Request, urlopen

import pytest

from housing import find
from housing.cli import seed_demo, state
from housing.collectors import PARSABLE_ADAPTERS
from housing.config import default_config, save_config
from housing.ranking import WEIGHT_PRESETS, score_all
from housing.routing import rank_listings
from housing.server import Handler
from housing.share import render_share_html
from housing.store import Store

ROOT = Path(__file__).parents[1]


def cases(store):
    """The demo homes scored by Python after each kind of change a slider makes in the browser."""
    saved = state(store)

    def case(name, *, weights="balanced", caps=None, hour=None, unknown=(), limited=()):
        start = copy.deepcopy(saved)
        for row in start["listings"]:
            if row["id"] in limited:
                row["amenities"] = [*(row.get("amenities") or []), "Income-restricted"]
        start["config"]["search"]["value_of_time_per_hour"] = hour
        start["routes"]["results"] = [r for r in start["routes"]["results"] if (r["listing_id"], r["person_id"]) not in unknown]
        config = start["config"]
        start["rankings"] = rank_listings(start["listings"], config["people"], start["routes"])
        start["scored"] = score_all(start["listings"], config, start["rankings"])
        edited = copy.deepcopy(config)
        for person in edited["people"]:
            person["max_minutes"] = (caps or {}).get(person["id"], person["max_minutes"])
        after = rank_listings(start["listings"], edited["people"], start["routes"])
        weights = WEIGHT_PRESETS[weights] if isinstance(weights, str) else weights
        start.pop("routes")
        return {"name": name, "state": start, "weights": weights, "caps": caps or {},
                "expected": score_all(start["listings"], edited, after, weights=weights)}

    first, second = saved["listings"][0]["id"], saved["listings"][1]["id"]
    return [
        case("as saved"),
        *(case(f"preset {name}", weights=name) for name in WEIGHT_PRESETS),
        case("tight caps", caps={"riley": 18, "morgan": 12, "sam": 25}),
        case("loose caps and a priced hour", caps={"riley": 60, "sam": 75}, hour=15.5),
        case("odd weights", weights={"rent": 1, "commute": 7, "bathrooms": 0, "space": 3, "evidence": 10}, hour=40),
        case("income limits", limited={first, second}),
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
    done = subprocess.run([node, "--test", str(ROOT / "tests/app.test.mjs")], capture_output=True, text=True,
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
    post(url + "/api/find", {"city": "Austin, TX", "beds": 2, "people": 2, "work": ["Alex: 500 W 2nd St, 40 min, transit or bike"]})
    status = until(url, lambda s: s["stage"] == "collect")
    assert status["workplaces"] == [{"name": "Alex", "place": "500 W 2nd St", "matched": "500 W 2nd St, AUSTIN, TX", "cap": 40, "modes": ["transit", "bike", "walk"]}]
    post(url + "/api/find/stop", {})
    status = until(url, lambda s: not s["running"])
    assert status["error"].startswith("Stopped") and status["result"] is None
    assert post(url + "/api/config", json.load(urlopen(url + "/api/state"))["config"])["saved"]  # The lock is free again.


def test_share_page_shows_one_row_per_home_with_its_other_sites(tmp_path):
    store = Store(tmp_path / "demo")
    seed_demo(store)
    current = state(store)
    html = render_share_html(current["listings"], current["config"], current["rankings"])
    assert html.count("Printing House Loft") == 1 and "3 Bed Loft Near the Loop" not in html
    assert "Also on example-portal $3,750, example-craigslist $3,690" in html
    assert "Bad day: Person 1 46" in html
    assert html.count("Check this price") == 1  # Said once, in full
