"""The app's own page: its arithmetic matches Python's, and what it asks the server for exists."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from housing.cli import seed_demo, state
from housing.ranking import WEIGHT_PRESETS, score_all
from housing.routing import rank_listings
from housing.store import Store

ROOT = Path(__file__).parents[1]


def cases(store):
    """The demo homes scored by Python after each kind of change a slider makes in the browser."""
    saved = state(store)

    def case(name, *, weights="balanced", caps=None, hour=None, unknown=()):
        start = copy.deepcopy(saved)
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
