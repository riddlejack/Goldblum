"""What someone does in their first hour with the app, done in a real browser against the demo.

Each script below is one visit: it presses what a person presses, then hands back what the page shows.
"""
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import ThreadingHTTPServer
import json
import subprocess
import threading
from urllib.request import Request, urlopen

import pytest

from housing.cli import seed_demo, state
from housing.config import default_config, save_config
from housing.server import Handler
from housing.store import Store
from test_browser import CHROME

pytestmark = pytest.mark.skipif(CHROME is None, reason="needs Chrome")

HELPERS = r"""
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
async function until(test, what) {
  for (let i = 0; i < 600; i += 1) { const got = test(); if (got) return got; await wait(25); }
  throw new Error(`waited too long for ${what || test}`);
}
const shown = (node) => Boolean(node && node.offsetParent);
const saved = () => fetch("/api/state").then((r) => r.json());
const send = (path, body) => fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const tab = (name) => $(`.tab-btn[data-tab="${name}"]`).click();
const panel = (name) => { $(`.filter[data-filter="${name}"]`).click(); return $$("#pop-body input"); };
function type(input, value) { input.value = value; input.dispatchEvent(new Event("input", { bubbles: true })); }
async function setRent(least, most) {
  const [min, max] = panel("rent");
  if (least !== null) type(min, least);
  if (most !== null) type(max, most);
  $("#pop-close").click();
  await wait(700);
}
const rent = () => $('.filter[data-filter="rent"] .filter-value').textContent;
const compared = () => $$(".compare-col-name").map((n) => n.textContent);
const status = (row, stage) => { const pick = row.querySelector("select"); pick.value = stage; pick.dispatchEvent(new Event("change")); };
// A visit can reload the page: what it keeps in `memory` is there afterwards, and it starts again from the top.
const memory = JSON.parse(sessionStorage.memory || "{}");
async function reload() { sessionStorage.memory = JSON.stringify(memory); location.reload(); await new Promise(() => {}); }
"""


@pytest.fixture
def visit(tmp_path, request):
    """Open the demo in Chrome, run one script in it and return what the script returns."""
    store = Store(tmp_path / "workspace")
    if getattr(request, "param", True):
        seed_demo(store)
    else:
        save_config(store.workspace, default_config("Chicago, IL"))
    answer, came = {}, threading.Event()

    class Visited(Handler):
        def do_GET(self):
            if self.path == "/visit.js":
                self.send(200, Visited.script, "text/javascript")
            elif self.path == "/":
                self.send(200, (urlopen(f"http://127.0.0.1:{plain.server_port}/").read().decode()).replace("</body>", '<script src="/visit.js"></script></body>'), "text/html")
            else:
                super().do_GET()

        def do_POST(self):
            if self.path != "/visited":
                super().do_POST()
                return
            answer.update(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send(200, {})
            came.set()

    lock = threading.Lock()
    plain, server = (ThreadingHTTPServer(("127.0.0.1", 0), partial(kind, store=store, lock=lock)) for kind in (Handler, Visited))
    for each in (plain, server):
        threading.Thread(target=each.serve_forever, daemon=True).start()

    def run(script):
        answer.clear()
        came.clear()
        Visited.script = f"""{HELPERS}
(async () => {{
  let answer;
  try {{
    await until(() => $("#listing-stack .home"), "the apartments");
    answer = {{ value: await (async () => {{ {script} }})() }};
  }} catch (error) {{ answer = {{ error: String(error.stack || error) }}; }}
  await send("/visited", answer);
}})();"""
        browser = subprocess.Popen([CHROME, "--headless=new", "--no-sandbox", f"--user-data-dir={tmp_path / 'profile'}", "--no-first-run", "--no-proxy-server", "--window-size=1400,900",
                                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--remote-debugging-port=0", f"http://127.0.0.1:{server.server_port}/"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert came.wait(60), "the page never answered"
        finally:
            browser.kill()
            browser.wait()
        assert "error" not in answer, answer["error"]
        return answer["value"]

    run.store = store
    run.url = f"http://127.0.0.1:{server.server_port}"
    yield run
    for each in (plain, server):
        each.shutdown()
        each.server_close()


def test_apartments_saved_later_join_the_comparison(visit):
    before, after = visit("""
      if (!memory.cleared) {
        for (const row of (await saved()).listings) if (row.pipeline.stage !== "found" || row.annotation.status === "shortlist") await send("/api/pipeline", { id: row.id, stage: "dropped" });
        memory.cleared = true;
        await reload();
      }
      const press = async (n) => { const b = $$("#listing-stack .btn-save").filter((x) => !x.classList.contains("is-on"))[0]; b.click(); await until(() => $("#saved-count").textContent === String(n), `${n} saved`); };
      await press(1);
      await press(2);
      tab("compare");
      const both = compared().length;
      tab("homes");
      $("#listing-stack .btn-save.is-on").click();
      await until(() => $("#saved-count").textContent === "1", "one left");
      tab("compare");
      return [both, compared().length];""")
    assert (before, after) == (2, 1)


def test_an_apartment_turned_down_can_come_straight_back(visit):
    out, hidden, listed, kept = visit("""
      const list = () => $$("#listing-stack .home-open").map((b) => b.textContent);
      const name = $$("#listing-stack .home").find((h) => !h.querySelector(".btn-save.is-on")).querySelector(".home-open").textContent;
      const count = $("#saved-count").textContent;
      const turnDown = async () => {
        $$("#listing-stack .home-open").find((b) => b.textContent === name).click();
        (await until(() => $$(".detail-actions .btn").find((b) => b.textContent === "Not for us"), "the button")).click();
        await until(() => !$("#undo").hidden && !list().includes(name), "it to go");
      };
      await turnDown();
      const out = !list().includes(name);
      $("#undo button").click();
      await until(() => list().includes(name), "it to come back");
      const hidden = $("#undo").hidden;
      await turnDown();
      tab("saved");
      $$(".saved-passed .passed-row").find((row) => row.textContent.includes(name)).querySelector("button").click();
      await wait(500);
      tab("homes");
      return [out, hidden, list().includes(name), $("#saved-count").textContent === count];""")
    assert out and hidden and listed and kept


def test_the_button_opens_the_site_that_showed_a_home_last(visit):
    old, new = ((datetime.now(timezone.utc) - timedelta(days=days)).isoformat() for days in (5, 0))
    home = {"address": "77 Invented Pl, Chicago, IL", "unit": "4", "rent": 3000, "bedrooms": 3, "bathrooms": 2, "sqft": 1500, "lat": 41.9, "lon": -87.65}
    visit.store.import_rows([
        {**home, "id": "stale", "source": "alpha", "title": "Full of facts", "amenities": ["Laundry"], "available_date": "2026-01-01", "url": "https://alpha.example/4", "observed_at": old},
        {**home, "id": "seen", "source": "beta", "url": "https://beta.example/4", "observed_at": new}])
    href, text, also = visit("""
      type($("#search-input"), "77 Invented");
      const open = await until(() => $$(".home-open").filter((b) => /77 Invented|Full of facts/.test(b.textContent))[0], "the home");
      open.click();
      const go = await until(() => $(".detail-side .btn-ink"), "the link");
      return [go.href, $(".detail").textContent, $(".card-also a").href];""")
    assert href == "https://beta.example/4" and also == "https://alpha.example/4" and "may be gone" not in text


def test_an_apartment_turned_down_frees_its_place_in_the_comparison(visit):
    full, refused, now, reloaded = visit("""
      const ticks = () => $$(".saved .check input");
      const names = () => $$(".saved").filter((row) => row.querySelector(".check input").checked).map((row) => row.dataset.saved);
      tab("saved");
      if (memory.after) return [...memory.after, names()];
      const full = names().length;
      for (let i = 0; i < 2; i += 1) {
        const rows = $$(".saved");
        status(rows.find((row) => row.querySelector(".check input").checked), "dropped");
        await until(() => $$(".saved").length === rows.length - 1, "it to go");
      }
      const next = ticks().find((box) => !box.checked);
      next.click();
      memory.after = [full, $("#notice").textContent, names()];
      await reload();""")
    assert full == 4 and refused == "" and len(now) == 3
    assert sorted(reloaded) == sorted(now)


def test_the_setup_page_shows_the_limits_in_use_and_keeps_the_rest(visit):
    value = visit("""
      await setRent(500, 1100);
      const range = panel("commute")[0];
      type(range, 30);
      $("#pop-close").click();
      tab("brief");
      const form = [$("#setup-budget").value, $("#setup-max-rent").value, $("#people-list input[type=number]").value];
      $("#setup-button").click();
      await until(() => /Saved/.test($("#setup-status").textContent), "the brief to save");
      $("#save-config-btn").click();
      await until(() => /saved/.test($("#config-status").textContent), "the household to save");
      const { search, people } = (await saved()).config;
      return { form, search, minutes: people[0].max_minutes, rent: rent() };""")
    assert value["form"] == ["1100", "3300", "30"]
    assert (value["search"]["max_rent"], value["search"]["min_rent"], value["minutes"]) == (3300, 1500, 30)
    assert value["rent"] == "$500 to $1,100 each"


def test_a_change_at_the_top_leaves_a_half_filled_setup_form_alone(visit):
    assert visit("""
      tab("brief");
      type($("#setup-sqft"), "900");
      tab("homes");
      await setRent(null, 1100);
      tab("brief");
      return [$("#setup-sqft").value, $("#setup-budget").value];""") == ["900", "1100"]


def test_one_more_person_changes_the_total_and_not_the_share(visit):
    search, shown, detail = visit("""
      tab("brief");
      type($("#setup-residents"), "4");
      $("#setup-button").click();
      await until(() => /Saved/.test($("#setup-status").textContent), "the brief to save");
      tab("homes");
      await until(() => /4/.test($("#people-box .filter-value").textContent), "the list to follow");
      return [(await saved()).config.search, rent(), $("#people-box .filter-value").textContent];""")
    assert (search["residents"], search["budget_per_person"], search["max_rent"]) == (4, 1300, 5200)
    assert (shown, detail) == ("Up to $1,300 each", "4 people")


def test_an_apartment_is_never_over_and_under_one_limit(visit):
    said = visit("""
      const { config } = await saved();
      await send("/api/config", { ...config, search: { ...config.search, residents: 4 } }); // $3,900 in all, beside $1,300 each
      if (!memory.set) { memory.set = true; await reload(); }
      $("#misses-btn").click();
      const card = $$("#misses-stack .home").find((c) => /each over your limit/.test(c.textContent));
      card.querySelector(".home-open").click();
      return [card.querySelector(".home-note").textContent, $("#detail").textContent];""")
    assert said[0].startswith("$") and "each under" not in said[1]


def test_new_roommates_join_the_split(visit):
    search, people, status = visit("""
      tab("brief");
      for (let i = 0; i < 2; i += 1) {
        $("#add-person-btn").click();
        const place = $$("#people-list .dest-row").at(-1).querySelectorAll("input");
        type(place[0], "Library");
        type(place[1], "41.88");
        type(place[2], "-87.63");
      }
      $("#setup-button").click(); // saves the other form, and must not take the new people off this one
      await until(() => /Saved/.test($("#setup-status").textContent), "the brief to save");
      $("#save-config-btn").click();
      await until(() => $("#config-status").textContent && $("#people-box .filter-value").textContent !== "3 people", "an answer");
      return [(await saved()).config.search, $("#people-box .filter-value").textContent, $("#config-status").textContent];""")
    assert (search["residents"], search["max_rent"], people) == (5, 6500, "5 people")
    assert "5 ways" in status


def test_a_half_typed_note_survives_a_change_to_another_apartment(visit):
    assert visit("""
      tab("saved");
      const id = $$(".saved")[1].dataset.saved;
      const mine = () => $(`.saved[data-saved="${CSS.escape(id)}"]`);
      mine().querySelector(".saved-foot-row button").click();
      type(mine().querySelectorAll(".saved-form input")[2], "Ask about the boiler");
      status($$(".saved")[0], "contacted");
      await until(() => $$(".saved select").filter((s) => s.value === "contacted").length, "the other to change");
      await wait(300);
      return mine().querySelectorAll(".saved-form input")[2].value;""") == "Ask about the boiler"


def test_back_closes_an_apartment_and_returns_to_the_tab_before(visit):
    steps = visit("""
      const now = () => [$(".tab-btn.is-active").dataset.tab, shown($("#detail"))];
      const back = async () => { history.back(); await wait(200); return now(); };
      const steps = [];
      $("#listing-stack .home-open").click();
      steps.push(now(), await back());
      tab("saved");
      $(".saved .home-open").click();
      steps.push(now(), await back(), await back());
      $("#listing-stack .home-open").click();
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
      await wait(200);
      steps.push(now());
      history.forward();
      await wait(200);
      steps.push(now());
      return steps;""")
    assert steps == [["homes", True], ["homes", False], ["homes", True], ["saved", False], ["homes", False], ["homes", False], ["homes", True]]


def test_a_warning_about_limits_goes_once_they_are_saved(visit):
    first, second, limit = visit("""
      await setRent(null, -5);
      const first = $("#notice").textContent;
      await setRent(null, 1200);
      return [first, $("#notice").textContent, (await saved()).config.search.max_rent];""")
    assert "not saved" in first and second == "" and limit == 3600


def test_a_lowest_rent_above_the_highest_is_named_as_the_problem(visit):
    title, said, buttons, fits = visit("""
      await setRent(1300, 900);
      const out = [$("#empty-title").textContent, $("#empty-message").textContent, $$("#empty-actions button").map((b) => b.textContent)];
      $("#empty-actions button").click();
      await wait(100);
      return [...out, rent()];""")
    assert "lowest rent" in title.lower() and "$1,300" in said and "$900" in said
    assert not any(b.startswith("Raise rent") for b in buttons) and fits == "Up to $900 each"


def test_a_limit_changed_just_before_a_reload_is_kept(visit):
    assert visit("""
      if (!memory.changed) {
        memory.changed = true;
        type(panel("rent")[1], 1100);
        await reload();
      }
      return rent();""") == "Up to $1,100 each"


def test_a_workplace_with_no_exact_match_offers_the_closest_places(visit):
    offered, taken, left = visit("""
      if (!memory.ready) {
        const { config } = await saved();
        const maybe = [{ matched: "Statehouse Varsity, 1500 North Pearl Street, Columbus", lat: 39.99, lon: -83 }];
        await send("/api/config", { ...config, filled_by_agent: true, not_placed: [{ name: "Riley", place: "Ohio Statehouse", minutes: 30, modes: ["bike"], why: "", maybe }] });
        memory.ready = true;
        await reload();
      }
      const row = await until(() => $$(".start-person").find((r) => r.querySelector(".p-maybe")), "the question");
      const offered = row.querySelector(".p-maybe button");
      const words = offered.textContent;
      offered.click();
      return [words, row.querySelector(".p-place input").value, $$(".start-person .p-maybe").length];""")
    assert offered == taken == "Statehouse Varsity, 1500 North Pearl Street, Columbus"
    assert left == 0


def test_lookup_beside_a_workplace_matches_as_a_search_does(visit, monkeypatch):
    court = {"address": "Statehouse Court, Sugarcreek Township, Greene County, Ohio, United States", "lat": 39.64, "lon": -84.05}
    varsity = {"address": "Statehouse Varsity, 1500, North Pearl Street, Chicago, Illinois, United States", "lat": 41.9, "lon": -87.65}
    monkeypatch.setattr("housing.geocode.geocode_any", lambda *a, **k: {"matches": [court, varsity], "provider": "test"})
    planner = []
    monkeypatch.setattr("housing.find._transitous", lambda *a, **k: planner)
    script = """
      tab("brief");
      const row = await until(() => $("#people-list .person-box"), "the roommates");
      const [place, lat] = row.querySelectorAll(".dest-row input");
      type(place, "Ohio Statehouse");
      const find = [...row.querySelectorAll("button")].find((b) => b.textContent === "Lookup");
      find.click();
      await until(() => find.textContent === "…", "the lookup to start");
      await until(() => find.textContent === "Lookup", "an answer");
      const empty = lat.value === "";
      $("#save-config-btn").click();
      const said = empty && await until(() => /Lookup/.test($("#config-status").textContent) && $("#config-status").textContent, "the save to be refused");
      const choice = row.querySelector(".p-maybe button");
      const offered = choice && choice.textContent;
      if (choice) choice.click();
      const note = row.querySelector(".matched-note").textContent;
      $("#save-config-btn").click();
      await until(() => /saved/.test($("#config-status").textContent), "the household to save");
      const kept = (await saved()).config.people[0].destinations[0];
      return [said, offered, note, kept.name, kept.lat];"""
    label = "Statehouse Varsity, 1500 North Pearl Street, Chicago, Illinois"
    assert visit(script) == ["Riley's workplace has no place on the map yet. Press Lookup beside it.", label, f"Matched to {label}", label, 41.9]  # Nothing is saved until one is picked.
    planner.append({"name": "Ohio Statehouse", "lat": 41.88, "lon": -87.63})
    assert visit(script) == [False, None, "Matched to Ohio Statehouse", "Ohio Statehouse", 41.88]


def test_a_trip_just_past_its_limit_never_reads_as_the_limit(visit, monkeypatch):
    def slower(store, real=state):  # The demo's trips are whole minutes, and real ones are not.
        value = real(store)
        for person in (p for ranking in value["rankings"] for p in ranking["people"] if p.get("worst_leg_minutes")):
            person["worst_leg_minutes"] += 0.3
            for trip in person["destinations"]:
                trip.update({key: trip[key] + 0.3 for key in ("outbound_minutes", "return_minutes") if trip.get(key)})
        return value

    monkeypatch.setattr("housing.server.state", slower)
    rows, details = visit("""
      const { config, rankings } = await saved();
      // Limits a third of a minute under each person's own trip to the first apartment
      const lead = $("#listing-stack .home").dataset.listing;
      const trips = rankings.find((r) => r.listing_id === lead).people;
      if (!memory.set) {
        await send("/api/config", { ...config, people: config.people.map((p) => ({ ...p, max_minutes: Math.floor(trips.find((t) => t.person_id === p.id).worst_leg_minutes) })) });
        memory.set = true;
        await reload();
      }
      const wrong = (text, limit) => Number(text) <= Number(limit);
      const said = $$(".trip[data-band=over]").map((t) => t.textContent.match(/([\\d.]+) min, limit ([\\d.]+)/));
      $("#listing-stack .home-open").click();
      await until(() => $(".commute-table"), "the apartment");
      const cells = $$(".commute-table tbody tr").flatMap((tr) => [...tr.querySelectorAll(".is-over")].map((td) => [td.textContent, tr.lastElementChild.textContent]));
      return [said.map((m) => wrong(m[1], m[2])), cells.map((c) => wrong(...c))];""")
    assert rows and not any(rows) and details and not any(details)


def test_square_feet_and_the_map_area_narrow_the_list(visit):
    everything, close_up, again, roomy, fewer = visit("""
      const count = () => $$("#listing-stack .home").length;
      const all = count();
      $("#load-map-btn").click();
      await until(() => shown($("#in-map")), "the map");
      $("#in-map-check").click();
      for (let i = 0; i < 4; i += 1) { $(".leaflet-control-zoom-in").click(); await wait(400); }
      const near = count();
      $("#reset-btn").click();
      const back = await until(() => count() === all && all, "the whole list");
      const fits = $("#count-line").textContent;
      type(panel("space")[0], 1300);
      await until(() => $("#count-line").textContent !== fits, "the shorter list");
      return [all, near, [back, $("#in-map-check").checked], $('.filter[data-filter="space"] .filter-value').textContent, [fits, $("#count-line").textContent].map((t) => parseInt(t, 10))];""")
    assert 0 <= close_up < everything and again == [everything, False]
    assert roomy == "1,300+" and fewer[1] < fewer[0]


@pytest.mark.parametrize("visit", [False], indirect=True)
def test_a_first_search_shows_each_site_as_it_answers(visit, monkeypatch):
    from housing import find
    row = {"source": "one", "title": "Invented flat", "address": "1 Example St, Chicago, IL", "rent": 1500, "bedrooms": 1, "bathrooms": 1}
    seen = threading.Event()

    def slow(store, ask, progress):
        store.import_rows([{**row, "source_id": "1"}])
        progress("collect", "running", "One: 1 apartment")
        assert seen.wait(40)
        store.import_rows([{**row, "source_id": "2", "address": "2 Example St, Chicago, IL"}])
        progress("collect", "running", "Two: 1 apartment")
        threading.Event().wait(3)
        return {"counts": {"homes": 2, "new": 2, "passing": 2, "to_check": 0, "untimed": 0}}

    monkeypatch.setattr(find, "run_find", slow)
    urlopen(Request(visit.url + "/api/find", b"{}", {"Content-Type": "application/json"})).close()
    monkeypatch.setattr(Store, "annotate", lambda *_: seen.set() or {})
    assert visit("""
      const during = [$$("#listing-stack .home").length, $("#run-title").textContent, shown($("#listing-stack"))];
      await send("/api/annotation", { id: "any" });
      await until(() => $$("#listing-stack .home").length === 2, "the second site");
      const running = !$("#run").classList.contains("is-done");
      await until(() => $("#run").classList.contains("is-done"), "the end");
      return [...during, running, $("#run-title").textContent];""") == [1, "Finding your apartments", True, True, "Search finished"]
