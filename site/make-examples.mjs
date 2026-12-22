// Refresh the saved example cities: node site/make-examples.mjs [--raw DIR] [city ...]
// One Transitous request per invented roommate (15 for all five cities), so run it only when the timetables have
// moved on, a few times a year. --raw DIR keeps the raw answers and reuses them. Neighbourhood names (`places`) are
// carried over from the existing file.
import { createRequire } from "node:module";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const R = createRequire(import.meta.url)("../housing/web/reach.js");
const AGENT = "goldblum-site-examples/1.0 (+https://github.com/riddlejack/goldblum)";

const SLACK = Number(process.env.SLACK ?? 1);
const args = process.argv.slice(2);
const rawAt = args.indexOf("--raw");
const raw = rawAt >= 0 ? args.splice(rawAt, 2)[1] : null;
const cities = JSON.parse(readFileSync(path.join(here, "examples/cities.json"), "utf8"));

for (const city of cities) {
  if (args.length && !args.includes(city.id)) continue;
  const time = R.arrivalTime(city.zone);
  const file = path.join(here, "examples", `${city.id}.json`);
  const places = existsSync(file) ? JSON.parse(readFileSync(file, "utf8")).places : [];
  const box = R.makeGrid(city.people.map((p) => ({ work: p })));
  let arrive = time;
  const names = [];
  const stops = [];
  for (const [i, person] of city.people.entries()) {
    const saved = raw && path.join(raw, `${city.id}${i}.json`);
    let answer;
    if (saved && existsSync(saved)) answer = JSON.parse(readFileSync(saved, "utf8"));
    else {
      const response = await fetch(R.oneToAllUrl("https://api.transitous.org", person, time), { headers: { "User-Agent": AGENT } });
      if (!response.ok) throw new Error(`${city.id} ${person.place}: HTTP ${response.status}`);
      answer = await response.json();
      if (saved) { mkdirSync(raw, { recursive: true }); writeFileSync(saved, JSON.stringify(answer)); }
      await new Promise((done) => setTimeout(done, 1500));
    }
    arrive = (answer.one && answer.one.arrival) || arrive;
    const rows = R.stopsFromOneToAll(answer, SLACK).filter((s) => s[0] > box.south && s[0] < box.north && s[1] > box.west && s[1] < box.east);
    // four numbers a stop, each position as the step from the one before: half the size of plain rows
    rows.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    let [lat0, lon0] = [0, 0];
    stops.push(rows.flatMap(([latD, lonD, minutes, name, rail]) => {
      const [lat, lon] = [Math.round(latD * 1e4), Math.round(lonD * 1e4)];
      let at = names.indexOf(name);
      if (at < 0) at = names.push(name) - 1;
      const row = [lat - lat0, lon - lon0, minutes, at * 2 + rail];
      [lat0, lon0] = [lat, lon];
      return row;
    }));
  }
  writeFileSync(file, JSON.stringify({ arrive, saved: new Date().toISOString().slice(0, 10), stops, names, places }));
  console.log(city.id, stops.map((s) => s.length / 4).join(" + "), "stops");
}
