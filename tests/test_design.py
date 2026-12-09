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


def _css():
    return (Path(__file__).resolve().parents[1] / "housing" / "web" / "style.css").read_text()


def _rule(css, selector, within=None):
    """The declarations of the first rule for `selector`, inside the @media block that starts with `within` if given."""
    if within:
        start = css.index(within)
        depth, i = 0, css.index("{", start)
        for i in range(i, len(css)):
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            if depth == 0:
                break
        css = css[start:i]
    match = re.search(r"(?:^|[\n}])\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, f"no rule for {selector!r}"
    return match.group(1)


def test_layout_holds_between_breakpoints():
    """Regressions found by sweeping 360 to 2000 px (v0.5.1)."""
    css = _css()
    # A card's facts wrap between facts: an unbroken row ran "Parking" into the commutes at 1360 and off a 390 phone
    specs = _rule(css, ".card-specs")
    assert "flex-wrap: wrap" in specs and "display: flex" in specs
    # The masthead's one line needs about 1000 px (wordmark, five tabs, two actions): at 720 the wordmark sat on the
    # Shortlist tab. The tabs take their own row from 1080 down, and the masthead's height says so.
    mast = _rule(css, ".masthead-inner", within="@media (max-width: 1080px)")
    assert "flex-wrap: wrap" in mast
    assert "--mast-h: 104px" in _rule(css, ":root", within="@media (max-width: 1080px)")
    # On a phone all five tabs fit: "Brief & sources" shows as "Brief" and its tail stays for screen readers
    more = _rule(css, ".tab-more", within="@media (max-width: 680px)")
    assert "position: absolute" in more and "display: none" not in more
    html = (Path(__file__).resolve().parents[1] / "housing" / "web" / "index.html").read_text()
    assert '<span class="tab-more"> &amp; sources</span>' in html
    # The next action uses the foot's spare room rather than a fixed 320 px, and never shrinks to a sliver
    nxt = _rule(css, ".foot-next")
    assert "max-width" not in nxt and "min-width: 14em" in nxt
    # Commute names and notes have room for "Morgan" and "1 min spare" in the narrow ledger
    line = _rule(css, ".commute-line", within="@media (max-width: 1280px)")
    widths = [int(w) for w in re.findall(r"(\d+)px", line.split("gap")[0])]
    assert widths[0] >= 50 and widths[-1] >= 72
