"""End-to-end tests for v0.5 overhaul: parser-to-store, any-city, Transitous, ranking, pipeline, recheck, share."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from unittest.mock import patch

from housing import collectors, geocode, matrix, recheck, routing
from housing.cities_meta import resolve_city_meta
from housing.cli import collect, install_skills, main, seed_demo, setup, state
from housing.config import default_config, load_config, save_config
from housing.ranking import score_all
from housing.search import assess, averaged_monthly_cost, effective_monthly_cost, parse_available_date, summarize
from housing.server import _bind_server
from housing.share import render_share_html
from housing.store import Store


OBSERVED = "2026-09-18T12:00:00Z"


def test_every_html_and_json_adapter_imports_cleanly_into_store(tmp_path):
    """Parser-to-store contract test: prevents ShowMojo/Craigslist/SabbaticalHomes string-bool regressions."""
    store = Store(tmp_path)

    showmojo_html = """
    <div class='listing js-listing' data-lat='41.91' data-long='-87.65' id='uid_sm1'>
      <a href='/l/sm1/200-example-st-apt-2a'></a>
      <div class='listing-city-state-zip'>Chicago, IL 60614</div>
      <div class='listing-address-header'>200 Example St - 2A</div>
      <p class='listing-title'>Pet friendly 3BR w/ garage & 2 months free</p>
      <div class='rent-info'><span class='price'>$3,600</span> /mo · Apartment · Available NOW · Cats ok, dogs allowed, garage parking</div>
      <div class='listing-icon-wrap'><img src='bed-icon.svg'>3</div>
      <div class='listing-icon-wrap'><img src='bath-icon.svg'>2</div>
      <div class='listing-icon-wrap'><img src='ruler-icon.svg'>1,450</div>
    </div>
    <div class='listing js-listing' id='uid_sm2'>
      <a href='/l/sm2/201-example-st'></a>
      <div class='listing-address-header'>201 Example St</div>
      <p class='listing-title'>Ask about pets and parking policy</p>
      <div class='rent-info'><span class='price'>$2,800</span> /mo · No pets allowed</div>
    </div>
    """

    craigslist_html = """
    <html><body>
      <li class="cl-static-search-result" title="3BR sunny unit cats ok parking available 1 month free">
        <a href="https://chicago.craigslist.org/chc/apa/d/test/7771234567.html">
          <div class="title">3BR 2ba sunny unit cats ok parking available 1 month free</div>
          <div class="price">$3,100</div>
          <div class="location">Pilsen</div>
        </a>
      </li>
    </body></html>
    """

    sabbatical_html = """
    <div class="listing-card">
      <a href="/rental/998123">View</a>
      <div class="listing-card-title" data-listing-title="Furnished 2BR">Furnished 2BR</div>
      <p>2 Bedrooms, 1.5 Bathrooms · 1100 sq ft · Available Oct 1 · From $2,400 / month · No pets · Garage included</p>
    </div>
    """

    json_feed = json.dumps({"listings": [{
        "source_id": "j1",
        "title": "London Flat",
        "address": "10 Example Rd, London",
        "rent": 2400,
        "bedrooms": 2,
        "bathrooms": 1,
        "pets": "cats allowed",
        "parking": "no parking",
        "concession_months": 1,
        "concession_text": "1 month free",
    }]})

    all_rows = []
    all_rows.extend(collectors.parse("showmojo", showmojo_html, "https://showmojo.com/a/l", "sm", OBSERVED))
    all_rows.extend(collectors.parse("craigslist", craigslist_html, "https://chicago.craigslist.org/search/apa", "cl", OBSERVED))
    all_rows.extend(collectors.parse("sabbaticalhomes", sabbatical_html, "https://www.sabbaticalhomes.com/city", "sh", OBSERVED))
    all_rows.extend(collectors.parse("json", json_feed, "https://feed.example/list.json", "jf", OBSERVED))

    res = store.import_rows(all_rows)
    assert res["observations_added"] == 5
    by_id = {r["id"]: r for r in store.listings()}
    assert by_id["sm:sm1"]["pets"] is True
    assert by_id["sm:sm1"]["parking"] is True
    assert by_id["sm:sm1"]["concession_months"] == 2.0
    assert by_id["sm:sm2"]["pets"] is False
    assert by_id["sm:sm2"]["parking"] is None
    assert by_id["cl:7771234567"]["pets"] is True
    assert by_id["cl:7771234567"]["parking"] is True
    assert by_id["cl:7771234567"]["concession_months"] == 1.0
    assert by_id["sh:998123"]["pets"] is False
    assert by_id["sh:998123"]["parking"] is True
    assert by_id["jf:j1"]["pets"] is True
    assert by_id["jf:j1"]["parking"] is False


def test_any_city_setup_resolves_timezone_currency_and_starter_sources(tmp_path):
    for city, exp_tz, exp_cur in (
        ("London, UK", "Europe/London", "GBP"),
        ("Seattle, WA", "America/Los_Angeles", "USD"),
        ("Berlin, Germany", "Europe/Berlin", "EUR"),
        ("Toronto, Canada", "America/Toronto", "CAD"),
        ("Chicago, USA", "America/Chicago", "USD"),
    ):
        ws = tmp_path / city.replace(" ", "_").replace(",", "")
        store = Store(ws)
        save_config(ws, default_config())
        res = setup(store, city, {"residents": 2, "budget_per_person": 1400, "min_bedrooms": 2})
        cfg = res["config"]
        assert cfg["timezone"] == exp_tz
        assert cfg["currency"] == exp_cur
        assert len(cfg["sources"]) >= 1
    assert resolve_city_meta("Austin")["timezone"] == "America/Chicago"


def test_move_in_date_parsing_and_effective_rent():
    ref = date(2026, 9, 1)
    assert parse_available_date("NOW", reference=ref) == ref
    assert parse_available_date("Immediately", reference=ref) == ref
    assert parse_available_date("12/15/26", reference=ref) == date(2026, 12, 15)
    assert parse_available_date("available October 1", reference=ref) == date(2026, 10, 1)
    assert parse_available_date("2026-10-01", reference=ref) == date(2026, 10, 1)

    # NOW always passes move-in filter even if target date is earlier than today
    assert assess({"rent": 2000, "available_date": "NOW"}, {"max_rent": 2500, "move_in_date": "2026-01-01"})["eligible"] is True

    # Free months are an average to know about, never a reason a home fits: you still pay $4,200 in most months.
    home = {"rent": 4200, "monthly_fees": 60, "concession_months": 2, "lease_months": 12}
    assert effective_monthly_cost(home) == 4260 and averaged_monthly_cost(home) == 3550
    assert assess(home, {"max_rent": 4200})["excluded"] == ["rent"] and assess(home, {"max_rent": 4260})["eligible"] is True
    assert averaged_monthly_cost({"rent": 4200}) is None


def test_nominatim_worldwide_geocoder_fallback_and_cache(tmp_path):
    class _Resp:
        def __init__(self, payload: bytes):
            self.payload = payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return self.payload[:n]

    body = json.dumps([{"display_name": "10 Downing St, London, UK", "lat": "51.5034", "lon": "-0.1276"}]).encode()
    with patch.object(geocode.request, "urlopen", return_value=_Resp(body)) as fetch, patch.object(geocode, "_sleep"):
        first = geocode.geocode_any("10 Downing St, London", tmp_path, city="London, UK", currency="GBP")
        second = geocode.geocode_any("10 Downing St, London", tmp_path, city="London, UK", currency="GBP")
    assert fetch.call_count == 1
    assert first["provider"] == "OpenStreetMap Nominatim"
    assert second["cached"] is True
    assert abs(first["matches"][0]["lat"] - 51.5034) < 1e-4


def test_transitous_any_city_routing_without_r_or_java(tmp_path, monkeypatch):
    calls = []

    def fake_fetch(self, path, *, body=None, query=None):
        calls.append(body["one"])
        homes = len(body["many"])
        return {
            "street_durations": [{"duration": 26 * 60}] * homes,
            "transit_durations": [[{"duration": 18 * 60, "transfers": 0}]] * homes,
        }

    monkeypatch.setattr(matrix.CommuteMatrix, "_fetch", fake_fetch)

    config = {
        "city": "London, UK",
        "timezone": "Europe/London",
        "currency": "GBP",
        "routing": {"engine": "transitous", "date": "2026-10-06", "cache": True},
        "people": [{
            "id": "alex",
            "name": "Alex",
            "modes": ["walk", "transit"],
            "max_minutes": 30,
            "destinations": [{"id": "work", "lat": 51.5155, "lon": -0.0922, "days_per_week": 4}],
        }],
    }
    listings = [{"id": "flat-1", "lat": 51.5313, "lon": -0.1261}]
    payload = routing.compute_routes(listings, config, tmp_path / "routing")
    assert payload["status"] == "success"
    assert payload["engine"]["name"] == "Transitous (MOTIS)"
    assert len(calls) == 10  # five sampled times out and back, walking included

    # Second run hits cache with zero extra requests
    calls.clear()
    second = routing.compute_routes(listings, config, tmp_path / "routing")
    assert second["cache"]["hit"] is True
    assert calls == []

    ranked = routing.rank_listings(listings, config["people"], payload)
    assert ranked[0]["complete"] is True
    assert ranked[0]["people"][0]["best_mode"] == "transit"
    assert ranked[0]["people"][0]["over_cap"] is False


def test_pipeline_recheck_share_privacy_and_skills_install(tmp_path, monkeypatch):
    ws = tmp_path / "demo"
    store = Store(ws)
    seed_demo(store)

    # Plant a fake private workplace & private note and verify share HTML omits both by default!
    cfg = load_config(ws)
    cfg["people"][0]["name"] = "SecretRoommateName"
    cfg["people"][0]["destinations"][0]["name"] = "SecretWorkplaceHQ"
    save_config(ws, cfg)
    store.update_pipeline("example-manager:south-loop-4b", stage="toured", note="PrivatePinCode9942")

    current = state(store)
    assert current["search_summary"]["sieve"]["total"] == 37  # Homes, not the 42 ads they came from.
    assert len(current["scored"]) == 42
    assert current["events"]

    html = render_share_html(current["listings"], current["config"], current["rankings"])
    assert "SecretRoommateName" not in html
    assert "SecretWorkplaceHQ" not in html
    assert "PrivatePinCode9942" not in html
    assert "41.9236" not in html  # destination lat omitted
    assert "Sunlit Corner Loft" in html

    # Recheck live URL handling (mocked 404 -> unavailable + event recorded)
    store.import_rows([{"id": "live1", "source": "s", "title": "Live Test", "url": "https://example.test/unit/1", "rent": 2000}])
    store.annotate("s:live1", "shortlist", "")
    monkeypatch.setattr(recheck.Visitor, "fetch", lambda self, url, source_id=None: (404, "Page not found"))
    rc = recheck.recheck_listings(store)
    assert rc["checked"] == 1 and rc["unavailable"] == 1
    assert any(e["event_type"] == "recheck" for e in store.events("s:live1"))

    # Skills install into clean directory
    skill_dir = tmp_path / "my-search"
    installed = install_skills(skill_dir)
    assert len(installed["skills"]) == 4
    assert (skill_dir / ".agents/skills/setup-search/SKILL.md").is_file()
    assert (skill_dir / ".claude/skills/setup-search/SKILL.md").is_file()


def test_honest_empty_collect_and_port_fallback(tmp_path):
    store = Store(tmp_path)
    save_config(tmp_path, default_config("Unknownsville"))
    res = collect(store)
    assert res["status"] == "no_sources"
    assert res["sources"] == []
    assert "No enabled sources" in res["message"]

    # Port fallback when requested port is busy
    first = _bind_server(store, 0)
    try:
        second = _bind_server(store, first.server_port)
        try:
            assert first.server_port < second.server_port < first.server_port + 20  # The next one free, which another program may hold.
        finally:
            second.server_close()
    finally:
        first.server_close()
