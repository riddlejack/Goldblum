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
    app = (Path(__file__).resolve().parents[1] / "housing" / "web" / "app.js").read_text(encoding="utf-8")
    match = re.search(r"const TIGHT_SHARE = ([0-9.]+);", app)
    assert match and float(match.group(1)) == TIGHT_SHARE


def test_share_page_says_commutes_in_words_in_the_interface_style(tmp_path):
    store = Store(tmp_path / "demo")
    seed_demo(store)
    current = state(store)
    html = render_share_html(current["listings"], current["config"], current["rankings"])
    # One sans and the site's ink, like the local interface
    assert "Spectral" not in html and "serif;" not in html.replace("sans-serif;", "")
    assert "#0f2e66" in html
    # 45 minutes against a 45-minute limit is close to it, so the limit is said; a short commute is only its minutes
    assert '<span data-band="tight">Person 1 <b>45 min</b>, limit 45</span>' in html
    assert re.search(r'<span data-band="under">Person \d <b>\d+ min</b></span>', html)
    assert "meter" not in html


def _css():
    return (Path(__file__).resolve().parents[1] / "housing" / "web" / "style.css").read_text(encoding="utf-8")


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
    css = _css()
    # The filter bar scrolls sideways once its boxes no longer fit, rather than wrapping under the sticky masthead
    assert "overflow-x: auto" in _rule(css, ".filters", within="@media (max-width: 1340px)")
    # Below 960 there is one column: a strip of the map opens it, a tap shows the whole map, and a home's details cover the window
    assert "order: -1" in _rule(css, ".side-pane", within="@media (max-width: 960px)")
    assert "display: none" in _rule(css, ".is-map .list-pane", within="@media (max-width: 960px)")
    assert "position: fixed" in _rule(css, ".has-detail .side-pane", within="@media (max-width: 960px)")
    # On a phone the tabs take their own row and the masthead's height, which everything sticky hangs from, says so
    assert "--mast-h: 100px" in _rule(css, ":root", within="@media (max-width: 680px)")
    # "Brief & sources" shows as "Brief" there and its tail stays for screen readers
    more = _rule(css, ".tab-more", within="@media (max-width: 680px)")
    assert "position: absolute" in more and "display: none" not in more
    html = (Path(__file__).resolve().parents[1] / "housing" / "web" / "index.html").read_text(encoding="utf-8")
    assert '<span class="tab-more"> &amp; sources</span>' in html


def test_limits_come_first_and_every_filter_has_a_panel():
    """People search by limits they can set, such as a rent cap, before any ranking."""
    web = Path(__file__).resolve().parents[1] / "housing" / "web"
    html, app = (web / "index.html").read_text(encoding="utf-8"), (web / "app.js").read_text(encoding="utf-8")
    offered = re.findall(r'data-filter="(\w+)"', html)
    assert offered[:5] == ["rent", "beds", "baths", "space", "commute"]
    table = app[app.index("const FILTERS = {"):app.index("const atLeast")]
    assert set(offered) == set(re.findall(r"^    (\w+): \{", table, flags=re.M))
    assert html.index('id="filters"') < html.index('id="listing-stack"')
    assert "weights-grid" not in html  # what matters most is one choice of four, not five sliders


def test_compare_corner_pins_like_its_row_and_column():
    """v0.6.1: on a 390 phone the "In rank order" corner slid 104 px down over "Cost and space", showing only "ch"."""
    css = _css()
    # Below 960 the table scrolls sideways in its own box, so the header row stops pinning under the masthead.
    # It must drop the masthead offset with it: a sticky cell keeps `top`, and inside that box it pushes the cell down.
    assert "overflow-x: auto" in _rule(css, ".compare-wrap", within="@media (max-width: 960px)")
    head = _rule(css, ".compare-table thead th", within="@media (max-width: 960px)")
    assert "position: static" in head and "top: auto" in head
    # On a phone the first column, corner included, pins sideways only, as the row labels do
    first = ".compare-table th:first-child, .compare-table td:first-child:not([colspan])"
    pinned = _rule(css, first, within="@media (max-width: 680px)")
    assert "position: sticky" in pinned and "left: 0" in pinned
    assert not re.search(r"(?<![-\w])top\s*:\s*(?!auto)", pinned)

def _rules(css):
    """(selector, declarations) for every innermost rule, comments removed."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def test_containers_carry_no_edge_stripes_or_resting_shadows():
    """Jack, v0.5.1: "Remove this behavior on the outside of every box." Sections part by space and 1px rules."""
    for sel, body in _rules(_css()):
        # A side border is only ever the drawn tick inside a checkbox, never an accent down a row, card or callout
        if re.search(r"border-(left|right)\s*:", body):
            assert sel == ".check input::after", sel
        # Shadows only outline a control, ring its focus, rule a sticky column, or lift what floats over the map
        for shadow in re.findall(r"box-shadow\s*:\s*([^;]+)", body):
            assert (
                shadow.strip().startswith(("inset", "none"))
                or "focus-visible" in sel
                or ".leaflet-" in sel
                or sel == ".pop"  # a filter's panel floats over the list
                or shadow.strip().startswith("1px 0 0 ")
            ), (sel, shadow)
    store_free = render_share_html([], {"city": "Chicago"}, [])
    assert "border-left" not in store_free and "box-shadow" not in store_free


def test_colour_on_text_only_where_it_carries_meaning():
    """Jack, v0.5.1: the summary's key numbers are black, not blue. Under a limit is the quiet default."""
    css = _css()
    assert "color: var(--ink)" in _rule(css, ".price b")
    for sel, body in _rules(css):
        # Nothing styles a value for being under its limit; only tight (amber) and over (red) colour words
        assert 'data-band="under"' not in sel, sel
    assert "var(--ink-3)" in _rule(css, ".trips")
