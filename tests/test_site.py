import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def build(out):
    spec = importlib.util.spec_from_file_location("site_build", ROOT / "site/build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build(out)


def test_page_maths_and_links():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    done = subprocess.run([node, "--test", str(ROOT / "tests/site.test.mjs")], capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-1000:]


def test_built_page_is_complete_and_uses_the_apps_own_reach_js(tmp_path):
    out = build(tmp_path / "page")
    html = (out / "index.html").read_text(encoding="utf-8")
    local = [ref for ref in re.findall(r'(?:src|href)="([^"#]+)"', html) if "://" not in ref]
    assert len(local) > 8
    for ref in local:
        assert not ref.startswith("/"), "Pages serves the site from a subfolder"
        assert (out / ref).is_file(), ref
    assert (out / "reach.js").read_bytes() == (ROOT / "housing/web/reach.js").read_bytes()
    assert (out / "vendor/maplibre/LICENSE.txt").is_file() and (out / "preview.png").is_file()
    assert not (out / "build.py").exists()


def test_page_keeps_its_promises_to_the_free_services_it_uses():
    html = (ROOT / "site/index.html").read_text(encoding="utf-8")
    for link in ("https://transitous.org/sources/", "https://transitous.org/donate/", "https://www.openstreetmap.org/copyright",
                 "https://github.com/riddlejack/Goldblum/issues"):
        assert f'href="{link}"' in html
    script = (ROOT / "site/page.js").read_text(encoding="utf-8")
    # lookups are made in two functions, and only the button's handler reaches them
    assert script.count("oneToAllUrl(") == 1 and script.count("/api/?") == 1
    assert script.count("readTimetables(") == 2 and script.count("locate(") == 2 and script.count("findArea();") == 1


def test_saved_examples_match_their_cities():
    cities = json.loads((ROOT / "site/examples/cities.json").read_text(encoding="utf-8"))
    assert [city["id"] for city in cities] == ["chicago", "new-york", "san-francisco", "london", "berlin"]
    for city in cities:
        saved = json.loads((ROOT / f"site/examples/{city['id']}.json").read_text(encoding="utf-8"))
        assert len(saved["stops"]) == len(city["people"]) and saved["places"]
        for flat, person in zip(saved["stops"], city["people"]):
            assert len(flat) % 4 == 0 and len(flat) > 4000
            assert max(flat[3::4]) // 2 < len(saved["names"]) and max(flat[2::4]) <= 75
            assert abs(sum(flat[0::4]) / 1e4 - person["lat"]) < 1.5  # the steps add up to the last stop's latitude


def test_hosted_demo_is_the_app_on_invented_apartments(tmp_path):
    out = build(tmp_path / "page") / "demo"
    html = (out / "index.html").read_text(encoding="utf-8")
    for ref in re.findall(r'(?:src|href)="([^"#]+)"', html):
        if "://" not in ref:
            assert not ref.startswith("/") and (out / ref).resolve().is_file(), ref
    assert html.index("demo.js") < html.index('src="app.js"') and "Every apartment here is invented" in html
    assert '"/api/' not in html and 'url("/' not in (out / "style.css").read_text(encoding="utf-8")
    assert (out / "app.js").read_bytes() == (ROOT / "housing/web/app.js").read_bytes()
    state = json.loads((out / "state.json").read_text(encoding="utf-8"))
    assert all(row["synthetic"] for row in state["listings"]) and "results" not in state["routes"]
    assert str(tmp_path) not in json.dumps(state)
    photos = [row["photo_url"] for row in state["listings"] if row.get("photo_url")]
    credits = (out / "photos/CREDITS.txt").read_text(encoding="utf-8")
    assert len(photos) == 6 and all((out / photo).is_file() and photo.split("/")[1] in credits for photo in photos)
    homes = [row for row in state["scored"] if row["group_lead"] == row["listing_id"]]
    # every feature the demo is there to show
    assert any(len(row["also_on"]) == 2 for row in homes) and sum(bool(row["price_flag"]) for row in homes) == 1
    assert any(row["beaten_by"] for row in homes) and any(row["eligible"] for row in homes)
    assert any(p["bad_day_over_cap"] and not p["over_cap"] for r in state["rankings"] for p in r["people"])
    assert any(row.get("concession_months") for row in state["listings"])
    area = json.loads((out / "reach.json").read_text(encoding="utf-8"))["people"]
    assert [(p["id"], p["cap"], p["dest"]) for p in area] == [
        (p["id"], p["max_minutes"], [p["destinations"][0]["lat"], p["destinations"][0]["lon"]]) for p in state["config"]["people"]]
    assert 'href="demo/index.html"' in (ROOT / "site/index.html").read_text(encoding="utf-8")
