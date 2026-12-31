// The maths and the links behind the public page. Run with: node --test tests/site.test.mjs
// (uv run pytest runs it too when node is installed). Every place here is invented.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";

const require = createRequire(import.meta.url);
const R = require("../housing/web/reach.js");
const L = require("../site/links.js");

const LAT = 45;
const north = (m) => LAT + m / 111320;
const east = (m) => 10 + m / (111320 * Math.cos((LAT * Math.PI) / 180));
const stop = (y, x, minutes, name = "", rail = 0) => [north(y), east(x), minutes, name, rail];
const work = { lat: LAT, lon: 10 };
const rider = (cap, stops, at = work) => ({ mode: "transit", cap, work: at, stops });

test("a trip is the better of walking straight there and walking to a stop", () => {
  const person = rider(30, [stop(8000, 0, 15)]);
  assert.equal(Math.round(R.minutesAt(person, north(540), east(0))), 10); // 540 m at 54 m a minute, no stop near
  assert.equal(Math.round(R.minutesAt(person, north(8000 + 540), east(0))), 26); // 15 + 10 walk + 1
  assert.ok(R.minutesAt(person, north(8000 + 1200), east(0)) > 100); // the stop is past the 20 minute walk
});

test("the stop index finds every stop in walking range, in all four directions and across bins", () => {
  const stops = [];
  for (let i = 0; i < 400; i += 1) stops.push(stop(((i * 7919) % 20000) - 10000, ((i * 104729) % 20000) - 10000, 5 + (i % 40)));
  const person = rider(30, stops);
  for (let i = 0; i < 200; i += 1) {
    const lat = north(((i * 6151) % 18000) - 9000);
    const lon = east(((i * 3571) % 18000) - 9000);
    let best = R.metres(lat, lon, work.lat, work.lon) / R.WALK_M_PER_MIN;
    for (const s of stops) {
      const walk = R.metres(lat, lon, s[0], s[1]) / R.WALK_M_PER_MIN;
      if (walk <= R.WALK_LIMIT_MIN) best = Math.min(best, s[2] + walk + R.STOP_EXTRA_MIN);
    }
    assert.ok(Math.abs(R.minutesAt(person, lat, lon) - best) < 1e-6);
  }
});

test("the map grid agrees with the exact answer at the middle of its cells", () => {
  const person = rider(30, [stop(6000, 2000, 12), stop(-4000, 500, 9), stop(-4300, 900, 8)]);
  const grid = R.makeGrid([person], { padKm: 12 });
  const field = R.minutesField(person, grid);
  for (let i = 0; i < 300; i += 1) {
    const r = (i * 37) % grid.rows;
    const c = (i * 101) % grid.cols;
    assert.ok(Math.abs(field[r * grid.cols + c] - R.minutesAt(person, grid.latAt(r), grid.lonAt(c))) < 0.3);
  }
});

test("bike and walk are straight-line estimates at their stated speeds", () => {
  assert.equal(Math.round(R.minutesAt({ mode: "bike", work }, north(5000), east(0))), 26); // 5 km x 1.3 at 15 km/h
  assert.equal(Math.round(R.minutesAt({ mode: "walk", work, stops: [stop(5000, 0, 1)] }, north(5000), east(0))), 93);
});

test("the zone is where everyone is within their own limit, inclusive", () => {
  const people = [rider(30, [stop(5000, 0, 20)]), rider(25, [stop(5000, 0, 10)], { lat: north(10000), lon: 10 })];
  const grid = R.makeGrid(people);
  const fields = people.map((p) => R.minutesField(p, grid));
  const both = R.combine(fields, [30, 25], grid);
  assert.ok(both.inside > 0 && both.km2 > 0);
  both.longest.forEach((v, i) => {
    const all = R.fits(fields[0][i], 30) && R.fits(fields[1][i], 25);
    assert.equal(v !== Infinity, all);
    if (all) assert.equal(v, Math.max(fields[0][i], fields[1][i]));
  });
  assert.equal(R.combine(fields, [20, 25], grid).inside, 0); // the shared stop needs 21
  assert.ok(R.fits(35.4, 35) && !R.fits(35.6, 35));
});

test("areas all fit, keep apart, carry names, and reach past the quickest ones", () => {
  const stops = [];
  for (let k = 0; k <= 12; k += 1) stops.push(stop(k * 1500, 0, 4 + k * 3, `Stop ${k}`, 1));
  const people = [rider(35, stops), rider(40, stops.map((s) => [s[0], s[1], s[2] + 3, s[3], 1]))];
  const grid = R.makeGrid(people);
  const fields = people.map((p) => R.minutesField(p, grid));
  const areas = R.bestAreas(people, fields, R.combine(fields, [35, 40], grid), grid, { places: [["Old Town", north(0), east(100)]] });
  assert.ok(areas.length >= 4);
  assert.equal(areas[0].area, "Old Town");
  assert.ok(areas.some((a) => a.outer) && areas.some((a) => !a.outer));
  for (const [i, a] of areas.entries()) {
    a.minutes.forEach((m, p) => assert.ok(m <= people[p].cap));
    for (const b of areas.slice(i + 1)) assert.ok(R.metres(a.lat, a.lon, b.lat, b.lon) > 1500);
  }
  assert.ok(Math.max(...areas.filter((a) => a.outer).map((a) => a.longest)) > Math.max(...areas.filter((a) => !a.outer).map((a) => a.longest)));
});

test("when nowhere fits, the closest miss names the smallest extra time", () => {
  const far = { lat: north(20000), lon: 10 };
  const people = [rider(20, [stop(10000, 0, 25, "Middle", 1)]), rider(20, [stop(10000, 0, 22, "Middle", 1)], far)];
  const miss = R.closestMiss(people);
  assert.deepEqual([miss.stop, miss.over, miss.minutes], ["Middle", 6, [26, 23]]);
});

test("one-to-all answers shrink without changing the answer", () => {
  const place = (y, x, name, modes) => ({ name, lat: north(y), lon: east(x), modes });
  const all = [
    { place: place(0, 0, "Main St Station", ["SUBWAY"]), duration: 5 },
    { place: place(0, 60, "Main & 1st", ["BUS"]), duration: 9 }, // beaten: a minute's walk from a 5 minute stop
    { place: place(0, 3000, "HILL/OAK", ["BUS"]), duration: 20 },
    { place: { name: "No position" }, duration: 3 },
  ];
  const stops = R.stopsFromOneToAll({ all });
  assert.deepEqual(stops.map((s) => [s[2], s[3], s[4]]), [[5, "Main St", 1], [20, "Hill/Oak", 0]]);
  assert.deepEqual(R.stopsFromOneToAll({}), []);
  const at = (n, duration) => ({ place: { lat: 43.04 + n / 500, lon: -87.91 }, duration });
  const row = (count, duration) => Array.from({ length: count }, (_, n) => at(n, duration));
  // Milwaukee: 15 places in half an hour, some with a stop on each side of the street, and the far ends of its coach lines
  assert.equal(R.placesInReach({ all: [...row(15, 20), ...row(15, 21), ...row(200, 70)] }), 15);
  assert.equal(R.placesInReach({ all: row(244, 25) }), 244);
  assert.equal(R.placesInReach({}), 0);
});

test("arrival is 9:00 local on an ordinary weekday soon", () => {
  assert.equal(R.arrivalTime("America/Chicago", Date.UTC(2027, 2, 5)), "2027-03-09T15:00:00Z"); // before the clocks change
  assert.equal(R.arrivalTime("America/Chicago", Date.UTC(2027, 2, 14)), "2027-03-16T14:00:00Z"); // after
  assert.equal(R.arrivalTime("Asia/Kolkata", Date.UTC(2027, 5, 7)), "2027-06-08T03:30:00Z");
  assert.equal(R.arrivalTime("Europe/London", Date.UTC(2026, 11, 23, 12)), "2027-01-05T09:00:00Z"); // over the holidays
});

test("time zones come from the country and state, then the sun", () => {
  assert.equal(L.zoneFor("US", "Texas", -97.7), "America/Chicago");
  assert.equal(L.zoneFor("US", "WA", -122), "America/Los_Angeles");
  assert.equal(L.zoneFor("GB", "England", 0), "Europe/London");
  assert.equal(L.zoneFor("MX", "", -99), "Etc/GMT+7");
  for (const zone of [L.zoneFor("AU", "Victoria", 145), L.zoneFor("CA", "Ontario", -79), L.zoneFor("XX", "", 100)]) R.arrivalTime(zone);
});

test("rental links carry the spot, the bedrooms and the whole rent", () => {
  const want = { beds: 2, rent: 3000, km: 1.6 };
  const links = (area) => Object.fromEntries(L.rentalLinks({ lat: 41.91, lon: -87.68, ...area }, want).map((l) => [l.name, new URL(l.url)]));
  const us = links({ country: "US", redfin: "29470/IL/Chicago" });
  assert.deepEqual(Object.keys(us), ["Zillow", "Redfin", "Craigslist"]);
  const state = JSON.parse(us.Zillow.searchParams.get("searchQueryState"));
  assert.ok(state.mapBounds.south < 41.91 && state.mapBounds.north > 41.91 && state.mapBounds.west < -87.68 && state.mapBounds.east > -87.68);
  assert.deepEqual([state.filterState.mp.max, state.filterState.beds.min], [3000, 2]);
  assert.match(us.Redfin.pathname, /city\/29470\/IL\/Chicago\/apartments-for-rent\/filter\/min-beds=2,max-price=3k,viewport=/);
  assert.equal(us.Craigslist.searchParams.get("radius"), "1.0"); // miles
  assert.deepEqual(Object.keys(links({ country: "GB", name: "Old Town", city: "London" })), ["OpenRent", "Craigslist"]);
  assert.deepEqual(Object.keys(links({ country: "DE", city: "Berlin" })), ["ImmoScout24", "Craigslist"]);
  assert.deepEqual(Object.keys(links({ country: "FR" })), ["Craigslist"]);
});

test("the command is ready to paste, and nothing in a shared link can escape its quotes", () => {
  const people = [{ name: "Ana", place: "1 Example Plaza, Springfield", cap: 35, mode: "transit" }, { name: "Ben", place: "Example Library", cap: 20, mode: "bike" }];
  assert.equal(L.findCommand("Springfield", people, { beds: 3, budget: 900 }), [
    'goldblum find "Springfield"', "--beds 3", "--budget 900", "--people 2",
    '--work "Ana: 1 Example Plaza, Springfield, 35 min, transit"', '--work "Ben: Example Library, 20 min, bike"',
  ].join(" \\\n  "));
  const nasty = L.findCommand('x"; rm -rf ~ #', [{ name: "$(id)", place: "`id` \\ \n!!", cap: 30, mode: "transit" }], { beds: 1, budget: 1 });
  assert.equal((nasty.match(/"/g) || []).length, 4);
  assert.doesNotMatch(nasty.replace(/ \\\n  /g, " "), /[$`\\!;~\n]/);
});

test("the command follows what is typed, and never pairs a new workplace with the old city", () => {
  const maya = { name: "Maya", place: "Example Tower", asked: "Example Tower", city: "Springfield", cap: 35, mode: "transit" };
  const state = { city: "Springfield", region: "Illinois", beds: 1, budget: 900, people: [maya] };
  assert.match(L.commandFor(state), /find "Springfield, Illinois"[^]*"Maya: Example Tower, Springfield, 35 min/);
  const moved = { ...state, people: [{ ...maya, place: "Example University, Shelbyville" }, { ...maya, name: "Sam" }] };
  assert.match(L.commandFor(moved), /find "Your city"[^]*"Maya: Example University, Shelbyville, 35 min[^]*"Sam: Example Tower, Springfield/);
  assert.doesNotMatch(L.commandFor({ ...state, people: [{ ...maya, place: "" }] }), /Example Tower/);
});

test("a shared link brings back the same page, and a broken one does no harm", () => {
  const state = { city: "Springfield", region: "OR", country: "US", beds: 2, budget: 950, spot: { lat: 45.1, lon: 10.2 },
    people: [{ name: "Ana ~ B", place: "Café & Co, 5 Main St", lat: 45, lon: 10, cap: 35, mode: "bike" }, { name: "", place: "", cap: 40, mode: "transit" }] };
  const back = L.fromFragment(`#${L.toFragment(state)}`);
  assert.deepEqual([back.city, back.region, back.country, back.beds, back.budget, back.spot], ["Springfield", "OR", "US", 2, 950, { lat: 45.1, lon: 10.2 }]);
  assert.deepEqual(back.people[0], { name: "Ana - B", place: "Café & Co, 5 Main St", lat: 45, lon: 10, cap: 35, mode: "bike" });
  assert.equal(back.people[1].lat, undefined);
  assert.equal(L.fromFragment(""), null);
  assert.equal(L.fromFragment("#map"), null);
  assert.deepEqual(L.fromFragment("#p=~~999,999~-5~rocket&beds=99").people[0], { name: "", place: "", cap: 10, mode: "transit" });
});

/* ------------------------------------------------------------ relay/worker.js: the public map's daily limit */

const { default: relay, counter, question, savedName } = await import("../relay/worker.js");

function relayWorld(limit) {
  const kept = new Map();
  const stored = new Map();
  const Count = counter(class { constructor() { this.ctx = { storage: { get: async (k) => stored.get(k), put: async (k, v) => stored.set(k, v) } }; } });
  const one = new Count();
  const waiting = [];
  return {
    one, waiting,
    env: {
      ORIGINS: "https://riddlejack.github.io http://localhost:8000", DAILY_LIMIT: String(limit),
      SAVED: { get: async (k) => kept.get(k) || null, put: async (k, v) => { kept.set(k, v); } },
      COUNT: { idFromName: (n) => n, get: () => one },
    },
    ask: async function ask(place, origin = "https://riddlejack.github.io") {
      const time = new Date(Date.now() + 3 * 864e5).toISOString().slice(0, 11) + "15:00:00Z";
      const response = await relay.fetch(new Request(R.oneToAllUrl("https://relay.example", place, time, 75), { headers: { Origin: origin } }), this.env, { waitUntil: (p) => waiting.push(p) });
      await Promise.all(waiting);
      return response;
    },
  };
}

test("the public map stops asking Transitous at its daily limit, and repeats cost nothing", async (t) => {
  const asked = [];
  t.mock.method(globalThis, "fetch", async (url) => { asked.push(String(url)); return new Response('{"all":[]}'); });
  const world = relayWorld(3);
  const at = (n) => ({ lat: 41 + n / 4, lon: -87.63 });
  for (const n of [0, 0, 1, 2, 1]) assert.equal((await world.ask(at(n))).status, 200);
  assert.equal(asked.length, 3);
  const refused = await world.ask(at(3));
  assert.deepEqual([refused.status, await refused.json()], [429, { error: "daily-limit" }]);
  assert.equal(refused.headers.get("Access-Control-Allow-Origin"), "https://riddlejack.github.io");
  assert.equal((await world.ask(at(2))).status, 200); // Saved places still answer.
  assert.equal(asked.length, 3);
  assert.equal((await world.ask(at(4), "https://elsewhere.example")).status, 403);
});

test("the limit covers any 24 hours, across midnight too", async () => {
  const { one } = relayWorld(0);
  const evening = Date.parse("2026-12-28T23:30:00Z");
  for (let n = 0; n < 5; n += 1) assert.equal(await one.take(5, evening), true);
  assert.equal(await one.take(5, evening + 3600e3), false);
  assert.equal(await one.take(5, evening + 23 * 3600e3), false);
  assert.equal(await one.take(5, evening + 25 * 3600e3), true);
});

test("the relay passes on only the map's own question", () => {
  const now = Date.parse("2026-12-28T12:00:00Z");
  const ask = (path) => question(new URL(path, "https://relay.example"), now);
  const good = ask("/api/v1/one-to-all?one=41.87891234,-87.6359&time=2027-01-05T15:00:00Z&maxTravelTime=999&extra=1");
  assert.equal(good, null); // more digits than the page ever sends
  const asked = new URLSearchParams(ask("/api/v1/one-to-all?one=41.8789,-87.6359&time=2027-01-05T15:00:00Z&maxTravelTime=999&extra=1"));
  assert.equal(asked.get("maxTravelTime"), "75");
  assert.equal(asked.has("extra"), false);
  for (const bad of ["/api/v1/plan?one=41.8,-87.6&time=2027-01-05T15:00:00Z", "/api/v1/one-to-all?one=41.8&time=2027-01-05T15:00:00Z",
    "/api/v1/one-to-all?one=99,-87.6&time=2027-01-05T15:00:00Z", "/api/v1/one-to-all?one=41.8,-87.6&time=2030-01-05T15:00:00Z", "/api/v1/one-to-all?one=41.8,-87.6"]) assert.equal(ask(bad), null, bad);
  assert.equal(savedName(asked.toString()), "stops:41.8789,-87.6359:15:00");
});
