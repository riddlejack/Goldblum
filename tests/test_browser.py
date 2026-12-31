import html
import json
import os
from importlib.resources import files
from pathlib import Path
import shutil
import subprocess

import pytest

from housing.browser import RECIPES, extraction_script


def generated_settings(script):
    return json.loads(script.rsplit(")(", 1)[1][:-1])


def test_packaged_reader_and_options_are_emitted_without_mutating_input():
    resource = files("housing").joinpath("browser_capture.js")
    assert resource.is_file() and resource.read_text(encoding="utf-8").startswith("(options) =>")
    options = {
        "source": "must-not-override",
        "recipe": "must-not-override",
        "limit": 17,
        "criteria": {"scope": "unfiltered"},
        "cards": ".listing",
        "link": "a.details",
    }
    original = json.loads(json.dumps(options))

    settings = generated_settings(extraction_script(
        "custom-assisted", "generic", "https://rentals.example/search", options,
    ))

    assert options == original
    assert settings == {
        **original,
        "source": "custom-assisted",
        "recipe": "generic",
        "search_url": "https://rentals.example/search",
    }
    assert set(RECIPES) == {
        "domu", "compass", "apartments", "zillow", "apartmentlist", "rentcafe", "redfin", "generic",
    }


def test_script_defaults_to_no_claim_about_applied_criteria_and_rejects_bad_options():
    settings = generated_settings(extraction_script("domu-assisted", "domu"))
    assert settings["criteria"] == {}
    with pytest.raises(ValueError, match="JSON object"):
        extraction_script("domu-assisted", "domu", options=[])
    with pytest.raises(ValueError, match="Unknown browser recipe"):
        extraction_script("domu-assisted", "unknown")


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is optional")
def test_generated_script_is_valid_javascript_and_refuses_zero_cards():
    script = extraction_script(
        "custom-assisted",
        "generic",
        "https://rentals.example/search",
        {"cards": ".listing", "link": "a.details", "criteria": {"scope": "unfiltered"}},
    )
    program = f"""
const capture = eval({json.dumps(f'({script})')});
global.location = {{href: "https://rentals.example/search"}};
global.document = {{querySelectorAll: () => [], querySelector: () => null}};
try {{
  capture();
  console.error("zero-card capture unexpectedly succeeded");
  process.exit(2);
}} catch (error) {{
  if (!String(error.message).includes("found no cards")) {{
    console.error(error.stack || error.message);
    process.exit(3);
  }}
}}
"""
    completed = subprocess.run(
        [shutil.which("node"), "-e", program], capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert completed.returncode == 0, completed.stderr


# ---- the Redfin recipe, run in a real headless browser on an invented page ----

CHROMES = [os.environ.get("GOLDBLUM_CHROME")] + [shutil.which(name) for name in ("google-chrome", "chromium", "chromium-browser", "chrome")] + [
    str(Path.home() / ".local/share/chrome-agents/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"),
]
CHROME = next((path for path in CHROMES if path and Path(path).exists()), None)


def redfin_card(number, street, label, price="", stats="", low=None):
    home = {"@type": "Accommodation", "name": f"{street}, Austin, TX, 78700",
            "url": f"https://www.redfin.com/TX/Austin/Invented-{number}/home/{number}",
            "address": {"streetAddress": street, "addressLocality": "Austin", "addressRegion": "TX", "postalCode": "78700"},
            "geo": {"latitude": 30.25, "longitude": -97.75}, "floorSize": {"value": "900-1,100" if low else "1,240"}}
    offer = {"@type": "Product", "offers": {"price": str(low or 2400), "priceCurrency": "USD"}}
    drawn = f'<span class="bp-Homecard__Price--value">{price}</span>{stats}' if price else ""
    return (f'<div data-rf-test-name="basicNode-homeCard" aria-label="Property at {street}, Austin, TX, 78700, {label}, [object Object]">'
            f'<a href="/TX/Austin/Invented-{number}/home/{number}">photo</a>{drawn}'
            f'<script type="application/ld+json">{json.dumps([home, offer])}</script></div>')


def run_in_chrome(script, body, folder):
    page = folder / "page.html"
    page.write_text(
        f'<!doctype html><meta charset="utf-8"><base href="https://www.redfin.com/">{body}<pre id="out"></pre>'
        f'<script>document.getElementById("out").textContent = JSON.stringify(({script})());</script>', encoding="utf-8")
    done = subprocess.run([CHROME, "--headless=new", "--no-sandbox", f"--user-data-dir={folder / 'profile'}", "--no-first-run",
                           "--host-resolver-rules=MAP * ~NOTFOUND", "--dump-dom", page.as_uri()],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    return json.loads(html.unescape(done.stdout.split('<pre id="out">')[1].split("</pre>")[0]))


@pytest.mark.skipif(CHROME is None, reason="needs Chrome")
def test_redfin_recipe_reads_exact_homes_and_refuses_starting_prices(tmp_path):
    stats = ('<span class="bp-Homecard__Stats--beds">3 beds</span><span class="bp-Homecard__Stats--baths">2 baths</span>'
             '<span class="bp-Homecard__Stats--sqft">1,240 sq ft</span>')
    body = (redfin_card(11, "12 Invented Ln Unit 4", "3 beds, 2 baths", "$2,400 /mo", stats)
            + redfin_card(22, "90 Pretend Ave", "1-3 bed, 1-2 bath", low=1100))
    search = "https://www.redfin.com/city/30818/TX/Austin/rentals"
    capture = run_in_chrome(extraction_script("redfin-assisted", "redfin", search, {"criteria": {"min_bedrooms": 3}}), body, tmp_path)
    house, building = capture["listings"]
    assert house["source_id"] == "11" and house["url"].endswith("/home/11")
    assert (house["rent"], house["bedrooms"], house["bathrooms"], house["sqft"], house["unit"]) == (2400, 3, 2, 1240, "4")
    assert house["address"] == "12 Invented Ln Unit 4, Austin, TX 78700" and (house["lat"], house["lon"]) == (30.25, -97.75)
    # Not drawn yet: only its lowest price and size ranges are known, so nothing exact is claimed.
    assert (building["rent"], building["bedrooms"], building["sqft"], building["grain"]) == (None, None, None, "property")
    assert "from $1100/mo" in building["notes"] and "1-3 bed" in building["notes"]
