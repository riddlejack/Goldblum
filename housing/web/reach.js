/* Where can a whole household live? Pure functions: no DOM, no network, no framework.
 *
 * One request to MOTIS/Transitous `one-to-all` returns every stop from which a workplace can be reached by 9:00 and
 * how many minutes before 9:00 you must leave that stop. From there the rest is arithmetic done on this machine:
 *
 *   minutes(home) = min( walk straight to work, min over stops within a 20 min walk of (stop minutes + walk + 1) )
 *
 * The walk is the straight line at 54 m/min (a detour factor of 1.25 at 4 km/h) plus one minute for the router's
 * whole-minute rounding. Both were fitted against Transitous' own door-to-door answers (one-to-many-intermodal) for 487
 * random points in Chicago, New York, San Francisco, London and Berlin: 1.3 min off on average, 92% within 3 min, and
 * one point wrongly called out of reach. Fitting on four cities and checking the fifth gives the same. These are
 * minutes before 9:00, so they include the wait after an early arrival; `plan` leaves that wait out and, taking its
 * fastest trip of the hour, reads about 3 min lower.
 *
 * Loads as a plain script (window.GoldblumReach) or with require(). */
(function (root) {
  "use strict";

  const WALK_M_PER_MIN = 54;
  const WALK_LIMIT_MIN = 20;
  const STOP_EXTRA_MIN = 1;
  const BIKE_M_PER_MIN = 250; // 15 km/h
  const BIKE_DETOUR = 1.3;
  const M_PER_DEG = 111320;
  const RAIL = /RAIL|SUBWAY|METRO|TRAM|SUBURBAN|LONG_DISTANCE|HIGHSPEED|FERRY/;

  const rad = (deg) => (deg * Math.PI) / 180;
  const mercY = (lat) => Math.log(Math.tan(Math.PI / 4 + rad(lat) / 2)) / (2 * Math.PI);
  const latOf = (y) => ((2 * Math.atan(Math.exp(y * 2 * Math.PI)) - Math.PI / 2) * 180) / Math.PI;

  function metres(aLat, aLon, bLat, bLon) {
    const k = Math.cos(rad((aLat + bLat) / 2));
    return Math.hypot((aLat - bLat) * M_PER_DEG, (aLon - bLon) * M_PER_DEG * k);
  }

  /* ------------------------------------------------------------ one-to-all: the request and its answer */

  /* 9:00 on the next ordinary Tuesday, Wednesday or Thursday, in the workplace's own time zone, as a UTC string. The
   * date is kept close because published timetables run out: asked in December 2026 for three weeks ahead, BART was
   * missing and West Oakland to downtown San Francisco took 57 minutes instead of 17. */
  function arrivalTime(timeZone, now, hour) {
    const day = new Date(now === undefined ? Date.now() : now);
    const quiet = (d) => (d.getUTCMonth() === 11 && d.getUTCDate() > 23) || (d.getUTCMonth() === 0 && d.getUTCDate() < 3);
    do day.setUTCDate(day.getUTCDate() + 1); while (![2, 3, 4].includes(day.getUTCDay()) || quiet(day));
    const wall = Date.UTC(day.getUTCFullYear(), day.getUTCMonth(), day.getUTCDate(), hour === undefined ? 9 : hour);
    let utc = wall;
    for (let i = 0; i < 2; i += 1) utc = wall - zoneOffset(timeZone, utc);
    return new Date(utc).toISOString().replace(".000Z", "Z");
  }

  function zoneOffset(timeZone, at) {
    const parts = {};
    const format = new Intl.DateTimeFormat("en-US", {
      timeZone, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric",
    });
    for (const part of format.formatToParts(at)) parts[part.type] = Number(part.value);
    return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute) - at;
  }

  function oneToAllUrl(base, place, time, maxMinutes) {
    const query = new URLSearchParams({
      one: `${place.lat},${place.lon}`, time, arriveBy: "true", maxTravelTime: String(maxMinutes || 75),
      maxPreTransitTime: String(WALK_LIMIT_MIN * 60), maxPostTransitTime: String(WALK_LIMIT_MIN * 60),
    });
    return `${base.replace(/\/+$/, "")}/api/v1/one-to-all?${query}`;
  }

  /* The raw answer is several megabytes, mostly stops that a neighbouring stop already beats. Drop those: a stop is
   * kept only if walking to it is the quickest way to stand there. `slack` also drops stops that save less than that
   * many minutes. Rows are [lat, lon, minutes, name, isRail]. */
  /* How many places about 100 m apart are within half an hour. Where a city's own buses are missing, coaches and a line
   * or two still leave a few (Columbus 4, Milwaukee 15, against 244 in Nashville), and drawing those looks like an answer. */
  function placesInReach(answer) {
    const near = ((answer && answer.all) || []).filter((item) => item.duration <= 30 && item.place && Number.isFinite(item.place.lat));
    return new Set(near.map((item) => `${item.place.lat.toFixed(3)},${item.place.lon.toFixed(3)}`)).size;
  }

  function stopsFromOneToAll(answer, slack) {
    const spare = slack || 0;
    const rows = [];
    for (const item of (answer && answer.all) || []) {
      const p = item.place || {};
      if (!Number.isFinite(p.lat) || !Number.isFinite(p.lon) || !Number.isFinite(item.duration)) continue;
      rows.push([p.lat, p.lon, item.duration, stopName(p.name), RAIL.test((p.modes || []).join(" ")) ? 1 : 0]);
    }
    rows.sort((a, b) => a[2] - b[2] || b[4] - a[4]);
    const bins = new Bins(400);
    const kept = [];
    for (const row of rows) {
      let beaten = false;
      bins.near(row[0], row[1], (other, m) => { if (other[2] + m / WALK_M_PER_MIN <= row[2] + spare) beaten = true; });
      if (beaten) continue;
      row[0] = Math.round(row[0] * 1e4) / 1e4;
      row[1] = Math.round(row[1] * 1e4) / 1e4;
      kept.push(row);
      bins.add(row);
    }
    return kept;
  }

  function stopName(name) {
    let text = String(name || "");
    if (text.length > 4 && text === text.toUpperCase()) text = text.toLowerCase().replace(/(^|[\s/&(-])(\p{L})/gu, (all, gap, first) => gap + first.toUpperCase());
    return text
      .replace(/^\d{3,5}\s+(?!(?:St|Street|Av|Ave|Avenue|Rd|Road)\b)(?=.*[/&])/i, "") // a stop's number, not a numbered street
      .replace(/\s*\((?:Berlin|London|[^)]*\b(?:line|stop \w+|drop off)\b[^)]*)\)/gi, "")
      .replace(/\s+(?:Underground|Railway|Rail|DLR|Overground|Subway|(?:\w+ Line)) Station$/i, "")
      .replace(/\s+Station$/i, "")
      .replace(/^(?:S\+U|S|U)\s+/, "")
      .replace(/\s+Bhf$/, "")
      .trim();
  }

  /* Points bucketed by position, for "what is near here". */
  class Bins {
    constructor(size) { this.size = size; this.map = new Map(); }
    key(lat, lon) {
      const row = Math.floor((lat * M_PER_DEG) / this.size);
      const k = Math.max(0.2, Math.cos(rad(Math.round(lat * 2) / 2)));
      return [row, Math.floor((lon * M_PER_DEG * k) / this.size), k];
    }
    add(item) {
      const [row, col] = this.key(item[0], item[1]);
      const id = `${row}:${col}`;
      const bin = this.map.get(id);
      if (bin) bin.push(item); else this.map.set(id, [item]);
    }
    near(lat, lon, visit) {
      const [row] = this.key(lat, lon);
      for (let r = row - 1; r <= row + 1; r += 1) {
        // the column width follows the row's own latitude, so look it up per row
        const col = this.key(Math.min(Math.max(lat, (r * this.size) / M_PER_DEG), ((r + 1) * this.size) / M_PER_DEG - 1e-9), lon)[1];
        for (let c = col - 1; c <= col + 1; c += 1) {
          for (const item of this.map.get(`${r}:${c}`) || []) visit(item, metres(lat, lon, item[0], item[1]));
        }
      }
    }
  }

  /* ------------------------------------------------------------ minutes from one point */

  /* person = {mode: "transit"|"bike"|"walk", cap, work: {lat, lon}, stops: [[lat, lon, minutes, ...]]} */
  function directMinutes(person, m) {
    return person.mode === "bike" ? (m * BIKE_DETOUR) / BIKE_M_PER_MIN : m / WALK_M_PER_MIN;
  }

  const indexes = new WeakMap();
  function indexOf(stops) {
    let bins = indexes.get(stops);
    if (!bins) {
      bins = new Bins(WALK_M_PER_MIN * WALK_LIMIT_MIN);
      for (const stop of stops) bins.add(stop);
      indexes.set(stops, bins);
    }
    return bins;
  }

  function minutesAt(person, lat, lon) {
    let best = directMinutes(person, metres(lat, lon, person.work.lat, person.work.lon));
    if (person.mode === "transit" && person.stops) {
      indexOf(person.stops).near(lat, lon, (stop, m) => {
        const walk = m / WALK_M_PER_MIN;
        if (walk <= WALK_LIMIT_MIN) best = Math.min(best, stop[2] + walk + STOP_EXTRA_MIN);
      });
    }
    return best;
  }

  const fits = (minutes, cap) => Math.round(minutes) <= cap;

  /* ------------------------------------------------------------ the map grid */

  /* A Mercator-aligned grid (so it lies flat on a web map) over the workplaces plus `padKm` on every side. */
  function makeGrid(people, options) {
    const { padKm = 32, maxCells = 900000, minCellM = 60 } = options || {};
    const lats = people.map((p) => p.work.lat);
    const lons = people.map((p) => p.work.lon);
    const mid = (Math.min(...lats) + Math.max(...lats)) / 2;
    const cos = Math.cos(rad(mid));
    const dLat = (padKm * 1000) / M_PER_DEG;
    const west = Math.min(...lons) - dLat / cos;
    const east = Math.max(...lons) + dLat / cos;
    const south = Math.min(...lats) - dLat;
    const north = Math.max(...lats) + dLat;
    const top = mercY(north);
    const height = top - mercY(south);
    const width = (east - west) / 360;
    const perMetre = 1 / (M_PER_DEG * 360 * cos);
    const size = Math.max(minCellM * perMetre, Math.sqrt((width * height) / maxCells));
    const cols = Math.ceil(width / size);
    const rows = Math.ceil(height / size);
    return {
      cols, rows, size, west, top, cellM: size / perMetre,
      east: west + cols * size * 360, north, south: latOf(top - rows * size),
      latAt: (row) => latOf(top - (row + 0.5) * size),
      lonAt: (col) => west + (col + 0.5) * size * 360,
    };
  }

  /* One person's minutes in every cell. The slow half (tens of milliseconds); it does not depend on their limit, so
   * dragging a limit never runs it again. */
  function minutesField(person, grid) {
    const { cols, rows } = grid;
    const field = new Float32Array(cols * rows);
    const colScale = grid.size * 360 * M_PER_DEG;
    const lat = new Float64Array(rows);
    const cos = new Float64Array(rows);
    for (let r = 0; r < rows; r += 1) { lat[r] = grid.latAt(r); cos[r] = Math.cos(rad(lat[r])); }
    const workCol = (person.work.lon - grid.west) / (grid.size * 360) - 0.5;
    for (let r = 0, i = 0; r < rows; r += 1) {
      const dy = (lat[r] - person.work.lat) * M_PER_DEG;
      for (let c = 0; c < cols; c += 1, i += 1) {
        const dx = (c - workCol) * colScale * cos[r];
        field[i] = directMinutes(person, Math.sqrt(dx * dx + dy * dy));
      }
    }
    if (person.mode !== "transit") return field;
    const limit = WALK_LIMIT_MIN * WALK_M_PER_MIN;
    for (const stop of person.stops || []) {
      const row = (grid.top - mercY(stop[0])) / grid.size - 0.5;
      const col = (stop[1] - grid.west) / (grid.size * 360) - 0.5;
      const reach = limit / grid.cellM + 1;
      const r1 = Math.min(rows - 1, Math.ceil(row + reach));
      const c0 = Math.max(0, Math.floor(col - reach));
      const c1 = Math.min(cols - 1, Math.ceil(col + reach));
      for (let r = Math.max(0, Math.floor(row - reach)); r <= r1; r += 1) {
        const dy = (lat[r] - stop[0]) * M_PER_DEG;
        for (let c = c0; c <= c1; c += 1) {
          const dx = (c - col) * colScale * cos[r];
          const m = Math.sqrt(dx * dx + dy * dy);
          if (m > limit) continue;
          const minutes = stop[2] + m / WALK_M_PER_MIN + STOP_EXTRA_MIN;
          const i = r * cols + c;
          if (minutes < field[i]) field[i] = minutes;
        }
      }
    }
    return field;
  }

  /* The fast half, run on every slider move. `longest` holds the longest commute where everyone fits and Infinity
   * elsewhere; `count` holds how many people fit. */
  function combine(fields, caps, grid) {
    const cells = grid.cols * grid.rows;
    const longest = new Float32Array(cells);
    const count = new Uint8Array(cells);
    fields.forEach((field, p) => {
      const cap = caps[p] + 0.5; // the same test as fits(): a commute shown as 35 min passes a 35 min limit
      for (let i = 0; i < cells; i += 1) {
        const v = field[i];
        if (v < cap) count[i] += 1;
        if (v > longest[i]) longest[i] = v;
      }
    });
    let inside = 0;
    let shortest = Infinity;
    for (let i = 0; i < cells; i += 1) {
      if (count[i] !== fields.length) { longest[i] = Infinity; continue; }
      inside += 1;
      if (longest[i] < shortest) shortest = longest[i];
    }
    return { longest, count, inside, shortest, km2: (inside * grid.cellM * grid.cellM) / 1e6 };
  }

  /* ------------------------------------------------------------ naming and picking areas */

  /* places = [[name, lat, lon]] (neighbourhoods); stops come from the people themselves. */
  function nearest(lat, lon, rows, latAt, lonAt, limitM) {
    let best = null;
    let bestM = limitM;
    const dLat = limitM / M_PER_DEG;
    for (const row of rows) {
      if (Math.abs(row[latAt] - lat) > dLat) continue;
      const m = metres(lat, lon, row[latAt], row[lonAt]);
      if (m < bestM) { bestM = m; best = row; }
    }
    return best;
  }

  function nameAt(people, lat, lon, places) {
    const place = nearest(lat, lon, places || [], 1, 2, 1500);
    let stop = null;
    for (const rail of [1, 0]) {
      for (const person of people) {
        const near = nearest(lat, lon, (person.stops || []).filter((s) => s[3] && s[4] === rail), 0, 1, rail ? 900 : 700);
        if (near && (!stop || metres(lat, lon, near[0], near[1]) < metres(lat, lon, stop[0], stop[1]))) stop = near;
      }
      if (stop) break;
    }
    return { area: place ? place[0] : "", stop: stop ? stop[3] : "" };
  }

  /* Spots where everyone fits, in two groups: `near` with the shortest longest commute, then `far` ones spread over the
   * rest of the zone, because the quickest spots are the city centre and the affordable ones often are not. Each is
   * at least `apartM` from the others and has a decent share of its surroundings inside the zone too. */
  function bestAreas(people, fields, combined, grid, options) {
    const { near = 3, far = 3, apartM = 1800, places = [] } = options || {};
    const { cols, rows } = grid;
    const seen = new Set();
    const candidates = [];
    const around = Math.max(1, Math.round(600 / grid.cellM));
    const consider = (r, c) => {
      const i = r * cols + c;
      if (r < around || c < around || r >= rows - around || c >= cols - around) return;
      if (seen.has(i) || combined.longest[i] === Infinity) return;
      seen.add(i);
      let sum = 0;
      for (const field of fields) sum += field[i];
      candidates.push({ score: combined.longest[i] + (0.25 * sum) / fields.length, r, c, gap: Infinity });
    };
    for (const person of people) {
      if (person.mode !== "transit") continue;
      for (const stop of person.stops || []) {
        consider(Math.floor((grid.top - mercY(stop[0])) / grid.size), Math.floor((stop[1] - grid.west) / (grid.size * 360)));
      }
    }
    if (!candidates.length) {
      const step = Math.max(1, Math.round(400 / grid.cellM));
      for (let r = 0; r < rows; r += step) for (let c = 0; c < cols; c += step) consider(r, c);
    }
    candidates.sort((a, b) => a.score - b.score);

    const picked = [];
    const add = (candidate, outer) => {
      const { r, c } = candidate;
      let inside = 0;
      let total = 0;
      for (let y = r - around; y <= r + around; y += 1) {
        for (let x = c - around; x <= c + around; x += 1) {
          total += 1;
          if (combined.longest[y * cols + x] !== Infinity) inside += 1;
        }
      }
      if (inside / total < 0.35) return false;
      const lat = grid.latAt(r);
      const lon = grid.lonAt(c);
      const minutes = people.map((person) => Math.round(minutesAt(person, lat, lon)));
      if (!minutes.every((m, p) => m <= people[p].cap)) return false; // the cell and the exact point can differ by a minute
      const name = nameAt(people, lat, lon, places);
      const label = name.area || name.stop;
      if (label && picked.some((p) => (p.area || p.stop) === label)) return false;
      picked.push({ lat, lon, minutes, longest: Math.max(...minutes), outer, ...name });
      for (const other of candidates) {
        const m = Math.hypot(other.r - r, other.c - c) * grid.cellM;
        if (m < other.gap) other.gap = m;
      }
      return true;
    };
    for (const candidate of candidates) {
      if (picked.length >= near) break;
      if (candidate.gap >= apartM) add(candidate, false);
    }
    let tries = 200;
    while (picked.length && picked.length < near + far && tries > 0) {
      tries -= 1;
      let widest = null;
      for (const candidate of candidates) if (!candidate.no && candidate.gap >= apartM && (!widest || candidate.gap > widest.gap)) widest = candidate;
      if (!widest) break;
      if (!add(widest, true)) widest.no = true;
    }
    const byLongest = (a, b) => a.longest - b.longest;
    return [...picked.filter((p) => !p.outer).sort(byLongest), ...picked.filter((p) => p.outer).sort(byLongest)];
  }

  /* When nowhere works: the spot that asks for the least extra time from whoever is furthest over. */
  function closestMiss(people, places) {
    let best = null;
    for (const person of people) {
      for (const stop of (person.mode === "transit" && person.stops) || [[person.work.lat, person.work.lon]]) {
        const minutes = [];
        let over = 0;
        for (const other of people) {
          const m = Math.round(minutesAt(other, stop[0], stop[1]));
          minutes.push(m);
          over = Math.max(over, m - other.cap);
          if (best && over >= best.over) break;
        }
        if (minutes.length === people.length && (!best || over < best.over)) best = { lat: stop[0], lon: stop[1], minutes, over };
      }
    }
    return best && { ...best, ...nameAt(people, best.lat, best.lon, places) };
  }

  const api = {
    WALK_M_PER_MIN, WALK_LIMIT_MIN, STOP_EXTRA_MIN, BIKE_M_PER_MIN, BIKE_DETOUR,
    metres, arrivalTime, oneToAllUrl, placesInReach, stopsFromOneToAll, stopName, minutesAt, fits, makeGrid, minutesField, combine,
    nameAt, bestAreas, closestMiss,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.GoldblumReach = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
