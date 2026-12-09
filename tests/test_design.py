"""The interface's shared rules: one band rule for limits in Python and JavaScript, and a share page that matches."""

from __future__ import annotations

from pathlib import Path
import re

from housing.cli import seed_demo, state
from housing.ranking import TIGHT_SHARE, limit_band
from housing.share import render_share_html
from housing.store import Store


def test_limit_band_places_values_against_their_limit():
    assert limit_band(24, 32) == "under"
    assert limit_band(28.7, 32) == "under"
    assert limit_band(28.8, 32) == "tight"  # within 10% of the cap
    assert limit_band(32, 32) == "tight"  # at the cap still passes
    assert limit_band(33, 32) == "over"
    assert limit_band(1100, 1300) == "under"
    assert limit_band(1250, 1300) == "tight"
    assert limit_band(1400, 1300) == "over"
    assert limit_band(None, 32) is None
    assert limit_band(20, None) is None
    assert limit_band(20, 0) is None


def test_browser_uses_the_same_tight_share_as_python():
    app = (Path(__file__).resolve().parents[1] / "housing" / "web" / "app.js").read_text()
    match = re.search(r"const TIGHT_SHARE = ([0-9.]+);", app)
    assert match and float(match.group(1)) == TIGHT_SHARE


def test_share_page_draws_bands_in_the_interface_style(tmp_path):
    store = Store(tmp_path / "demo")
    seed_demo(store)
    current = state(store)
    html = render_share_html(current["listings"], current["config"], current["rankings"])
    # One sans and the site's ink, like the local interface
    assert "Spectral" not in html and "serif;" not in html.replace("sans-serif;", "")
    assert "#0f2e66" in html
    # Commutes and rent carry their band: Riley's 31 minutes against a 32-minute cap is tight
    assert 'data-band="under"' in html
    assert 'data-band="tight"' in html
    assert "1 min spare" in html
    assert "under budget" in html
    assert 'class="cap"' in html
