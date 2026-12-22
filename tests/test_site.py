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
    done = subprocess.run([node, "--test", str(ROOT / "tests/site.test.mjs")], capture_output=True, text=True)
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
