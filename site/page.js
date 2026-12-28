/* The public page. Everything on screen comes from `state`; the maths is in reach.js, the links in links.js, the map
 * in map.js. Travel-time and place lookups happen only inside findArea(), when someone presses the button. */
(function () {
  "use strict";

  const R = window.GoldblumReach;
  const Links = window.GoldblumLinks;
  const $ = (id) => document.getElementById(id);
  const MAX_PEOPLE = 6;
  const MAX_MIN = 75;
  const FEW_STOPS = 30;
  const LOOKUPS_A_DAY = 40; // per browser; Transitous is run by volunteers
  const KEEP_DAYS = 14;
  const dark = window.matchMedia("(prefers-color-scheme: dark)");

  const state = { city: "", region: "", country: "", people: [], beds: 3, budget: 0, spot: null, view: -1, places: [] };
  let cities = [];
  let map = null;
  let grid = null;
  let zone = null; // the last combine(): {longest, count, km2}
  let ready = []; // the people the map covers
  let areas = [];
  let pins = [];
  let areaPins = [];
  let touched = false;
  let busy = false;
  let nextId = 1;

  /* ------------------------------------------------------------ small helpers */

  function h(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (key === "style") for (const [prop, v] of Object.entries(value)) node.style.setProperty(prop, v);
      else if (value === true) node.setAttribute(key, "");
      else if (value !== false && value !== null && value !== undefined) node.setAttribute(key, value);
    }
    node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
    return node;
  }

  const hue = (i) => `var(--p${i % 6})`;
  const nameOf = (person, i) => person.name.trim() || `Person ${i + 1}`;
  const letter = (person, i) => (person.name.trim()[0] || String(i + 1)).toUpperCase();
  const chip = (person, i) => h("span", { class: "chip", style: { "--hue": hue(i) }, "aria-hidden": "true" }, letter(person, i));
  const band = (minutes, cap) => (minutes > cap ? "over" : minutes > cap * 0.9 ? "tight" : "under"); // as in ranking.limit_band
  const isReady = (p) => Number.isFinite(p.lat) && p.place === p.asked && (p.mode !== "transit" || Boolean(p.stops));
  const later = (fn, ms) => { let timer; return () => { clearTimeout(timer); timer = setTimeout(fn, ms); }; };

  function listNames(people) {
    const names = people.map((p) => nameOf(p, state.people.indexOf(p)));
    return names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  }

  async function getJson(url, options) {
    const response = await fetch(url, { signal: AbortSignal.timeout(45000), ...options });
    if (!response.ok) {
      const why = await response.json().then((body) => body.error, () => "");
      throw Object.assign(new Error(`HTTP ${response.status}`), { status: why === "daily-limit" ? why : response.status });
    }
    return response.json();
  }

  /* ------------------------------------------------------------ people */

  function makePerson(p) {
    return { id: nextId++, name: "", place: "", cap: 40, mode: "transit", stops: null, note: "", bad: false, ...p, asked: Number.isFinite(p.lat) ? p.place : null };
  }

  function forget(person) {
    person.stops = null;
    person.field = null;
  }

  function renderPeople() {
    const rows = state.people.map((person, i) => {
      const id = `p${person.id}`;
      const out = h("output", { for: `${id}-cap` });
      const showCap = () => {
        out.replaceChildren(String(person.cap), " min", h("span", { class: "per" }, " max"));
        range.style.setProperty("--at", `${((person.cap - 10) / (MAX_MIN - 10)) * 100}%`);
        range.setAttribute("aria-valuetext", `${person.cap} minutes`);
      };
      const range = h("input", {
        type: "range", id: `${id}-cap`, min: 10, max: MAX_MIN, step: 1, value: person.cap, "aria-label": `${nameOf(person, i)}'s longest trip`,
        oninput: () => { person.cap = Number(range.value); showCap(); changed("limit"); },
      });
      const name = h("input", {
        type: "text", value: person.name, maxlength: 40, placeholder: "Name", "aria-label": `Name of person ${i + 1}`,
        oninput: () => {
          person.name = name.value;
          mark.textContent = letter(person, i);
          changed("name");
        },
      });
      const place = h("input", {
        type: "text", value: person.place, maxlength: 160, placeholder: "Work or school, city", "aria-label": `Where ${nameOf(person, i)} works or studies`,
        oninput: () => {
          person.place = place.value;
          person.note = ""; person.bad = false;
          note.hidden = true;
          changed("place");
        },
      });
      const mode = h("select", {
        "aria-label": `How ${nameOf(person, i)} travels`,
        onchange: () => { person.mode = mode.value; person.field = null; changed("mode"); },
      }, [["transit", "Transit"], ["bike", "Bike"], ["walk", "Walk"]].map(([v, text]) => h("option", { value: v, selected: person.mode === v }, text)));
      const mark = chip(person, i);
      const note = h("p", { class: "person-note", hidden: !person.note, "data-tone": person.bad ? "bad" : null }, person.note);
      showCap();
      return h("li", { class: "person" },
        h("div", { class: "person-line" }, mark, name, place,
          h("button", {
            class: "drop", type: "button", "aria-label": `Remove ${nameOf(person, i)}`, disabled: state.people.length < 2,
            onclick: () => { state.people.splice(state.people.indexOf(person), 1); state.view = -1; renderPeople(); changed("people"); $("add").focus(); },
          }, "×")),
        h("div", { class: "person-limit" }, mode, range, out),
        note);
    });
    $("people").replaceChildren(...rows);
    $("add").disabled = state.people.length >= MAX_PEOPLE;
  }

  /* ------------------------------------------------------------ the map */

  const RAMPS = {
    light: { all: ["#a3bdec", "#6f95d8", "#3f6ab8", "#143a82"], wash: [15, 46, 102, 20] },
    dark: { all: ["#25457f", "#3965b3", "#6594e6", "#aacaff"], wash: [141, 180, 255, 20] },
  };

  function mix(a, b, t) {
    const hex = (c) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16));
    const [x, y] = [hex(a), hex(b)];
    return x.map((v, i) => Math.round(v + (y[i] - v) * t));
  }

  function ramp() {
    const set = dark.matches ? RAMPS.dark : RAMPS.light;
    if (state.view < 0) return set.all.map((c) => mix(c, c, 0));
    const own = getComputedStyle(document.documentElement).getPropertyValue(`--p${state.view % 6}`).trim();
    const ground = dark.matches ? "#161b24" : "#f4f5f7";
    return [0.38, 0.58, 0.78, 0.98].map((t) => mix(ground, own, t));
  }

  /* Four steps of five or ten minutes, counted down from the longest limit, so the palest edge is where time runs out. */
  function paint() {
    const single = state.view >= 0 ? state.people[state.view] : null;
    if (!ready.length || !zone || (single && !single.field)) { map.clear(); $("legend").hidden = true; return; }
    const top = Math.ceil((single ? single.cap : Math.max(...ready.map((p) => p.cap))) / 5) * 5;
    const wide = single || top - zone.shortest > 27 ? 10 : 5;
    const deepest = Math.min(3, Math.ceil(top / wide) - 1);
    const colors = ramp();
    const packed = (rgb, a) => ((a << 24) | (rgb[2] << 16) | (rgb[1] << 8) | rgb[0]) >>> 0;
    const steps = colors.map((c) => packed(c, 235));
    const wash = packed((dark.matches ? RAMPS.dark : RAMPS.light).wash, (dark.matches ? RAMPS.dark : RAMPS.light).wash[3]);
    const cells = grid.cols * grid.rows;
    const rgba = new Uint8ClampedArray(cells * 4);
    const pixels = new Uint32Array(rgba.buffer);
    const values = single ? single.field : zone.longest;
    const limit = single ? single.cap + 0.5 : Infinity;
    const short = ready.length - 1;
    const used = [0, 0, 0, 0];
    for (let i = 0; i < cells; i += 1) {
      const v = values[i];
      if (v < limit) {
        const step = Math.max(0, Math.min(deepest, Math.floor((top + 0.5 - v) / wide)));
        pixels[i] = steps[step];
        used[step] += 1;
      } else if (!single && short > 0 && zone.count[i] === short) pixels[i] = wash;
    }
    map.paint(grid, rgba);
    renderLegend(top, wide, colors, used, single);
  }

  function renderLegend(top, wide, colors, used, single) {
    const row = h("div", { class: "legend-row" });
    for (let s = 3; s >= 0; s -= 1) {
      if (!used[s]) continue;
      const to = top - s * wide;
      row.append(h("span", {}, h("i", { style: { background: `rgb(${colors[s].join(" ")})` } }), !row.children.length ? `to ${to}` : String(to)));
    }
    const legend = $("legend");
    legend.hidden = false;
    legend.replaceChildren(h("div", { class: "legend-title" }, single ? `${nameOf(single, state.view)}'s trip, minutes` : ready.length > 1 ? "Longest trip for anyone, minutes" : "Trip, minutes"));
    if (row.children.length) legend.append(row);
    if (!single && ready.length > 1) {
      const wash = (dark.matches ? RAMPS.dark : RAMPS.light).wash;
      legend.append(h("div", { class: "legend-wash" },
        h("i", { style: { background: `rgb(${wash.slice(0, 3).join(" ")} / ${dark.matches ? 0.2 : 0.14})` } }), ready.length === 2 ? "Works for one of you" : "Works for all but one"));
    }
  }

  function renderViews() {
    const button = (index, children, color) => h("button", {
      class: "view", type: "button", "aria-pressed": String(state.view === index), style: color ? { "--hue": color } : {},
      onclick: () => { state.view = index; renderViews(); paint(); $("views").children[index + 1].focus(); },
    }, children);
    const usable = state.people.length > 1;
    $("views").hidden = !usable;
    $("views").replaceChildren(button(-1, ["Everyone"]), ...state.people.map((p, i) => button(i, [chip(p, i), nameOf(p, i)], hue(i))));
  }

  function renderPins() {
    for (const pin of pins) pin.remove();
    pins = state.people.flatMap((person, i) => {
      if (!Number.isFinite(person.lat)) return [];
      const label = h("div", { class: "pin" }, chip(person, i), h("b", {}, person.asked || person.place));
      return [window.L.marker([person.lat, person.lon], { icon: window.L.divIcon({ className: "", html: label, iconSize: [0, 0] }), interactive: false, keyboard: false, zIndexOffset: 400 }).addTo(map.leaflet)];
    });
  }

  function renderAreaPins() {
    for (const pin of areaPins) pin.remove();
    const pin = (spot, text, title, open) => {
      const marker = window.L.marker([spot.lat, spot.lon], {
        icon: window.L.divIcon({ className: "", html: h("div", { class: `spot-pin${open ? " is-open" : ""}` }, text), iconSize: [24, 24] }), title, alt: title, zIndexOffset: open ? 900 : 600,
      }).addTo(map.leaflet);
      marker.on("click", () => choose(spot, true));
      return marker;
    };
    areaPins = areas.map((area, i) => pin(area, String(i + 1), area.area || area.stop, isOpen(area)));
    if (state.spot && !areas.some(isOpen)) areaPins.push(pin(state.spot, "•", "The spot you picked", true));
  }

  function fitMap() {
    const points = state.people.filter((p) => Number.isFinite(p.lat)).map((p) => [p.lat, p.lon]);
    if (zone && zone.inside) {
      // the middle 96% of the zone each way, so one far-off speck doesn't shrink everything else
      const byRow = new Uint32Array(grid.rows);
      const byCol = new Uint32Array(grid.cols);
      for (let i = 0; i < zone.longest.length; i += 1) {
        if (zone.longest[i] === Infinity) continue;
        byRow[Math.floor(i / grid.cols)] += 1;
        byCol[i % grid.cols] += 1;
      }
      const at = (counts, share) => { let left = zone.inside * share; return counts.findIndex((n) => (left -= n) <= 0); };
      points.push([grid.latAt(at(byRow, 0.02)), grid.lonAt(at(byCol, 0.02))], [grid.latAt(at(byRow, 0.98)), grid.lonAt(at(byCol, 0.98))]);
    }
    if (!points.length) return;
    map.leaflet.invalidateSize();
    const phone = $("map").clientWidth < 600;
    map.leaflet.fitBounds(points, { paddingTopLeft: phone ? [18, 50] : [40, 64], paddingBottomRight: phone ? [18, 30] : [110, 50], maxZoom: 13, animate: false });
  }

  /* ------------------------------------------------------------ working it out */

  let gridKey = "";
  function recompute() {
    ready = state.people.filter(isReady);
    if (!ready.length) { zone = null; grid = null; gridKey = ""; return; }
    const key = ready.map((p) => `${p.lat},${p.lon}`).sort().join(" ");
    const spread = Math.max(...ready.map((a) => R.metres(a.lat, a.lon, ready[0].lat, ready[0].lon)));
    if (spread > 150000) { zone = null; map.clear(); return; }
    if (key !== gridKey) {
      grid = R.makeGrid(ready.map((p) => ({ work: p })));
      gridKey = key;
      for (const p of state.people) p.field = null;
    }
    for (const p of ready) {
      p.work = p;
      if (!p.field) p.field = R.minutesField(p, grid);
    }
    for (const p of state.people) if (!ready.includes(p)) p.field = null;
    zone = R.combine(ready.map((p) => p.field), ready.map((p) => p.cap), grid);
  }

  let frame = 0;
  const settle = later(() => { renderAnswer(); saveFragment(); }, 110);

  function changed(what) {
    touched = true;
    if (what === "name") { renderViews(); renderPins(); settle(); return; }
    if (what === "limit") {
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; recompute(); paint(); });
    } else {
      if (what !== "wants") { recompute(); renderViews(); renderPins(); paint(); }
      renderGo();
    }
    settle();
  }

  /* ------------------------------------------------------------ the answer in words */

  const groupWord = (n) => ["", "you", "both of you", "all three of you", "all four of you", "all five of you", "all six of you"][n];

  function renderAnswer() {
    const answer = $("answer");
    const sub = $("answer-sub");
    const missing = state.people.filter((p) => !isReady(p));
    areas = zone && zone.inside ? R.bestAreas(ready, ready.map((p) => p.field), zone, grid, { places: state.places }) : [];
    const everyone = missing.length ? listNames(ready) : groupWord(state.people.length);
    if (!ready.length) {
      answer.textContent = "Fill in where you each work, then press Find our area.";
      sub.textContent = "";
    } else if (!zone) {
      answer.textContent = "These workplaces are too far apart to share an apartment.";
      sub.textContent = "Check that each place is in the right city.";
    } else if (!zone.inside || !areas.length) {
      const miss = R.closestMiss(ready, state.places);
      answer.textContent = `Nowhere works for ${everyone} yet.`;
      const over = miss.minutes.map((m, i) => [m - ready[i].cap, ready[i]]).filter(([m]) => m > 0).sort((a, b) => b[0] - a[0]);
      sub.textContent = over.length
        ? `The closest is near ${miss.area || miss.stop || "the middle"}: ${over.map(([m, p]) => `${nameOf(p, state.people.indexOf(p))} would need ${m} more min`).join(", ")}. Drag a limit up to see it open.`
        : "Only a few corners fit. Drag a limit up to see more.";
    } else {
      const miles = state.country === "US" || state.country === "GB";
      const size = miles ? zone.km2 / 2.59 : zone.km2;
      const round = size < 10 ? Math.max(1, Math.round(size)) : Number(size.toPrecision(2));
      answer.textContent = `The blue area works for ${everyone}.`;
      const best = areas[0];
      sub.textContent = `About ${round.toLocaleString("en")} ${miles ? "square miles" : "km²"}. ${ready.length > 1 ? `Around ${best.area || best.stop}, nobody travels more than ${best.longest} min.` : `Around ${best.area || best.stop} it takes ${best.longest} min.`}`;
    }
    if (missing.length && ready.length) sub.textContent += ` ${listNames(missing)} ${missing.length > 1 ? "aren't" : "isn't"} on the map yet: press Find our area.`;
    renderAreas();
    renderAreaPins();
    renderCommand();
  }

  const same = (a, b) => R.metres(a.lat, a.lon, b.lat, b.lon) < 160;
  const isOpen = (area) => Boolean(state.spot && same(area, state.spot));

  function choose(spot, fromMap) {
    touched = true;
    state.spot = state.spot && same(spot, state.spot) && !fromMap ? null : { lat: spot.lat, lon: spot.lon };
    renderAreas();
    renderAreaPins();
    saveFragment();
    if (!state.spot) return;
    if (!map.leaflet.getBounds().pad(-0.15).contains([spot.lat, spot.lon])) map.leaflet.panTo([spot.lat, spot.lon]);
    if (fromMap) {
      const row = document.querySelector(".area.is-open");
      if (row) row.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }

  function areaRow(area, number) {
    const open = isOpen(area);
    const title = area.area || area.stop || "This spot";
    const near = area.area && area.stop ? `near ${area.stop}` : "";
    const minutes = area.minutes;
    const row = h("li", { class: `area${open ? " is-open" : ""}` },
      h("button", { class: "area-btn", type: "button", "aria-expanded": String(open), onclick: () => choose(area, false) },
        h("span", { class: "area-num" }, number),
        h("span", { class: "area-name" }, h("span", {}, title), near && h("span", { class: "area-near" }, near)),
        h("span", { class: "area-mins" }, minutes.map((m, i) => h("span", { class: "area-min", "data-band": band(m, ready[i].cap) },
          chip(ready[i], state.people.indexOf(ready[i])), h("span", { class: "sr-only" }, `${nameOf(ready[i], state.people.indexOf(ready[i]))} `), String(m))))));
    if (open) row.append(detail(area));
    return row;
  }

  function detail(area) {
    const bars = area.minutes.map((m, i) => {
      const person = ready[i];
      const spare = person.cap - m;
      const mark = band(m, person.cap);
      const words = spare < 0 ? `${m} min, ${-spare} over` : spare === 0 ? `${m} min, at the limit` : `${m} min, ${spare} to spare`;
      return h("div", { class: "bar-row" }, h("span", {}, nameOf(person, state.people.indexOf(person))),
        h("span", { class: "bar" }, h("i", { "data-band": mark, style: { width: `${Math.min(100, (m / MAX_MIN) * 100)}%` } }), h("u", { style: { left: `${(person.cap / MAX_MIN) * 100}%` } })),
        h("span", { "data-band": mark }, words));
    });
    const city = cities.find((c) => c.redfin && R.metres(area.lat, area.lon, c.people[0].lat, c.people[0].lon) < c.km * 1000);
    const spot = { lat: area.lat, lon: area.lon, name: area.area || area.stop, city: state.city, country: state.country, redfin: city && city.redfin };
    const links = Links.rentalLinks(spot, { beds: state.beds, rent: state.budget * state.people.length, km: 1.6 });
    return h("div", { class: "detail" }, bars,
      h("p", { class: "rentals" }, h("span", {}, "Apartments for rent here:"), links.map((l) => h("a", { href: l.url, target: "_blank", rel: "noopener noreferrer" }, l.name))));
  }

  function renderAreas() {
    const focused = document.activeElement && document.activeElement.closest && document.activeElement.closest(".area");
    const index = focused ? [...document.querySelectorAll(".area")].indexOf(focused) : -1;
    const outer = areas.findIndex((area) => area.outer);
    $("areas").replaceChildren(...areas.flatMap((area, i) => [
      i === 0 && h("li", { class: "areas-split" }, ready.length > 1 ? "Shortest trips for all of you" : "Shortest trips"),
      i === outer && h("li", { class: "areas-split" }, ready.length > 1 ? "Further out, still within everyone's limit" : "Further out, still within your limit"),
      areaRow(area, String(i + 1)),
    ]).filter(Boolean));
    const custom = state.spot && ready.length && zone && !areas.some(isOpen);
    if (custom) {
      const spot = { ...state.spot, minutes: ready.map((p) => Math.round(R.minutesAt(p, state.spot.lat, state.spot.lon))), ...R.nameAt(ready, state.spot.lat, state.spot.lon, state.places) };
      $("spot").replaceChildren(h("ol", {}, areaRow(spot, "•")));
    } else $("spot").replaceChildren();
    if (index >= 0) { const again = document.querySelectorAll(".area")[index]; if (again) again.querySelector("button").focus({ preventScroll: true }); }
  }

  function renderCommand() {
    $("command").textContent = `uv tool install git+https://github.com/riddlejack/goldblum\n${Links.commandFor(state)}`;
  }

  /* ------------------------------------------------------------ looking things up, only on the button */

  function renderGo(text, bad) {
    const button = $("go");
    const note = $("go-note");
    const waiting = state.people.filter((p) => p.place.trim() && !isReady(p));
    button.disabled = busy || !waiting.length;
    button.textContent = busy ? "Working…" : "Find our area";
    note.toggleAttribute("data-tone", false);
    if (bad) note.setAttribute("data-tone", "bad");
    note.textContent = text !== undefined ? text : !touched ? "Made-up roommates. Type in your own workplaces to see your map." : waiting.length ? "Reads the timetables once for each new workplace." : "Drag a limit and the map redraws. Change a workplace to look somewhere else.";
  }

  function tell(person, text, bad) {
    person.note = text;
    person.bad = Boolean(bad);
    const row = $("people").children[state.people.indexOf(person)];
    const note = row && row.querySelector(".person-note");
    if (!note) return;
    note.textContent = text;
    note.hidden = !text;
    note.toggleAttribute("data-tone", false);
    if (bad) note.setAttribute("data-tone", "bad");
  }

  async function locate(person, settings) {
    const known = state.people.filter((p) => p !== person && Number.isFinite(p.lat) && p.place === p.asked);
    const q = new URLSearchParams({ q: person.place.trim(), limit: "1", lang: "en" });
    if (known.length) { q.set("lat", known[0].lat.toFixed(2)); q.set("lon", known[0].lon.toFixed(2)); }
    const answer = await getJson(`${settings.geocoder}/api/?${q}`);
    const hit = answer.features && answer.features[0];
    if (!hit) return false;
    const at = hit.properties;
    const round = (v) => Math.round(v * 1e4) / 1e4; // about 10 m: enough for a commute, less exact than an address
    Object.assign(person, {
      lon: round(hit.geometry.coordinates[0]), lat: round(hit.geometry.coordinates[1]), asked: person.place,
      city: at.city || (at.type === "city" ? at.name : "") || at.county || "", country: at.countrycode || "", region: at.state || "", nation: at.country || "",
      found: [at.name, [at.housenumber, at.street].filter(Boolean).join(" "), at.city].filter((v, i, all) => v && all.indexOf(v) === i).join(", "),
    });
    forget(person);
    // a famous name can match the wrong place, so say when a word that was typed is missing from the match
    const plain = (text) => text.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "");
    const typed = plain(person.place.split(",")[0]).split(/[^\p{L}\p{N}]+/u).filter((w) => w.length > 1 && !/^(st|street|ave?|avenue|rd|road|dr|drive|blvd|ln|lane|the|of|at|and|\d+(st|nd|rd|th))$/.test(w));
    const sure = typed.every((w) => plain(person.found).includes(w));
    person.said = sure ? `Found: ${person.found}` : `Closest match: ${person.found}. If that's wrong, type its street address and city.`;
    return true;
  }

  const store = {
    read(key) { try { return JSON.parse(localStorage.getItem(`goldblum:${key}`)); } catch { return null; } },
    write(key, value) {
      const text = JSON.stringify(value);
      try { localStorage.setItem(`goldblum:${key}`, text); } catch {
        try { // full: drop our saved timetables and try once more
          for (const k of Object.keys(localStorage)) if (k.startsWith("goldblum:stops:")) localStorage.removeItem(k);
          localStorage.setItem(`goldblum:${key}`, text);
        } catch { /* private mode: go without */ }
      }
    },
  };
  const stopsKey = (p) => `stops:${p.lat},${p.lon}`;

  function savedStops(person) {
    const kept = store.read(stopsKey(person));
    return kept && Date.now() - kept.at < KEEP_DAYS * 864e5 ? kept.rows : null;
  }

  async function readTimetables(person, settings) {
    const today = new Date().toISOString().slice(0, 10);
    const used = store.read("lookups") || {};
    const count = used.day === today ? used.count : 0;
    if (count >= LOOKUPS_A_DAY) throw Object.assign(new Error("limit"), { status: "limit" });
    store.write("lookups", { day: today, count: count + 1 });
    const zoneName = Links.zoneFor(person.country, person.region, person.lon);
    const answer = await getJson(R.oneToAllUrl(settings.router, person, R.arrivalTime(zoneName), MAX_MIN));
    const rows = R.placesInReach(answer) > FEW_STOPS ? R.stopsFromOneToAll(answer, 0.5) : [];
    if (rows.length) store.write(stopsKey(person), { at: Date.now(), rows });
    return rows;
  }

  function failure(error) {
    if (error.status === "limit") return "That's enough lookups for one day from this browser. The timetable service is run by volunteers, so please come back tomorrow.";
    if (error.status === "daily-limit") return "This map has used up its free timetable lookups for today, for everyone. The example cities still work, and so do Bike and Walk. Try again tomorrow.";
    if (error.status === 429 || error.status >= 500) return "The timetable service is busy. Everything already on the map still works; try again in a minute.";
    if (!navigator.onLine) return "You're offline. Everything already on the map still works.";
    return "No answer from the timetable service. Everything already on the map still works; try again in a minute.";
  }

  async function findArea() {
    if (busy) return;
    const waiting = state.people.filter((p) => p.place.trim() && !isReady(p));
    if (!waiting.length) return;
    busy = true;
    touched = true;
    renderGo("");
    let trouble = "";
    try {
      const settings = await getJson("config.json", { cache: "no-cache" });
      const live = settings.live;
      for (const person of waiting) {
        if (!live) break;
        if (person.asked !== person.place || !Number.isFinite(person.lat)) {
          tell(person, "Finding this place…");
          if (!await locate(person, settings)) {
            tell(person, "Couldn't find that place. Try the street address with the city.", true);
            continue;
          }
          renderPins();
        }
        const said = person.said || "";
        if (person.mode === "transit") {
          person.stops = savedStops(person);
          if (!person.stops) {
            tell(person, "Reading the timetables…");
            const rows = await readTimetables(person, settings);
            if (!rows.length) {
              tell(person, "Too few bus and train times reach here to draw this. Bike and Walk still work.", true);
              continue;
            }
            person.stops = rows;
          }
        }
        tell(person, said);
      }
      if (!live) trouble = settings.message || "Lookups are paused because the free timetable service is under load. The example cities still work.";
    } catch (error) {
      trouble = failure(error);
      for (const p of waiting) if (/…$/.test(p.note)) tell(p, "");
    }
    busy = false;
    const first = state.people.find((p) => p.city && p.place === p.asked);
    if (first) {
      state.city = first.city;
      state.country = first.country;
      state.region = ["US", "CA", "AU"].includes(first.country) ? first.region : first.nation;
      const near = cities.find((c) => R.metres(first.lat, first.lon, c.people[0].lat, c.people[0].lon) < 60000);
      state.places = near ? await placesOf(near) : [];
    }
    state.spot = null;
    markCity();
    recompute();
    renderViews();
    renderPins();
    fitMap();
    paint();
    renderGo(trouble || undefined, Boolean(trouble));
    renderAnswer();
    saveFragment();
    if (!state.places.length && map.gl) map.gl.once("idle", () => { state.places = map.placeNames(); renderAnswer(); });
  }

  /* ------------------------------------------------------------ saved example cities and shared links */

  const files = new Map();
  function example(city) {
    if (!files.has(city.id)) files.set(city.id, getJson(`examples/${city.id}.json`).catch((error) => { files.delete(city.id); throw error; }));
    return files.get(city.id);
  }
  const placesOf = (city) => example(city).then((data) => data.places, () => []);

  function unpack(flat, names) {
    const rows = [];
    let lat = 0;
    let lon = 0;
    for (let i = 0; i < flat.length; i += 4) {
      lat += flat[i];
      lon += flat[i + 1];
      rows.push([lat / 1e4, lon / 1e4, flat[i + 2], names[flat[i + 3] >> 1], flat[i + 3] & 1]);
    }
    return rows;
  }

  /* Timetables already on hand for these people: the saved example's, or this browser's own. Asks nobody. */
  async function fillFromSaved(city) {
    let data = null;
    if (city) { try { data = await example(city); } catch { data = null; } }
    state.places = data ? data.places : [];
    for (const person of state.people) {
      if (!Number.isFinite(person.lat)) continue;
      const at = data ? city.people.findIndex((p) => Math.abs(p.lat - person.lat) < 6e-5 && Math.abs(p.lon - person.lon) < 6e-5) : -1;
      person.stops = at >= 0 ? unpack(data.stops[at], data.names) : savedStops(person);
    }
  }

  function markCity() {
    for (const button of $("cities").children) button.setAttribute("aria-pressed", String(button.textContent === state.city));
  }

  async function show(next, city) {
    Object.assign(state, { spot: null, view: -1, ...next });
    state.people = state.people.map(makePerson);
    $("beds").value = state.beds || "";
    $("budget").value = state.budget || "";
    markCity();
    renderPeople();
    renderViews();
    await fillFromSaved(city);
    recompute();
    renderPins();
    fitMap();
    paint();
    renderGo();
    renderAnswer();
  }

  function showCity(city) {
    return show({ city: city.name, region: city.region, country: city.country, people: city.people, beds: city.beds, budget: city.budget }, city);
  }

  const saveFragment = later(() => {
    if (!touched) return;
    history.replaceState(null, "", `#${Links.toFragment({ ...state, people: state.people.map((p) => (p.place === p.asked ? p : { ...p, lat: undefined, lon: undefined })) })}`);
  }, 250);

  function start() {
    const linked = Links.fromFragment(location.hash);
    if (!linked) {
      // open on the visitor's own side of the world; their clock says enough
      const clock = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
      const home = { "America/New_York": "new-york", "America/Los_Angeles": "san-francisco", "Europe/London": "london", "Europe/Dublin": "london" }[clock]
        || (clock.startsWith("Europe/") ? "berlin" : "chicago");
      return showCity(cities.find((c) => c.id === home));
    }
    touched = true;
    const near = cities.find((c) => linked.people.some((p) => Number.isFinite(p.lat) && R.metres(p.lat, p.lon, c.people[0].lat, c.people[0].lon) < 60000));
    return show(linked, near);
  }

  async function copy(button, text, done) {
    const before = button.textContent;
    try { await navigator.clipboard.writeText(text); button.textContent = done; } catch { button.textContent = "Copy didn't work"; }
    setTimeout(() => { button.textContent = before; }, 2200);
  }

  async function boot() {
    map = new window.ZoneMap($("map"), dark.matches);
    $("command").textContent = "";
    $("form").addEventListener("submit", (event) => { event.preventDefault(); findArea(); });
    $("add").addEventListener("click", () => {
      state.people.push(makePerson({}));
      renderPeople();
      changed("people");
      $("people").lastElementChild.querySelector("input").focus();
    });
    $("beds").addEventListener("input", () => { state.beds = Math.min(9, Math.max(0, Number($("beds").value) || 0)); changed("wants"); });
    $("budget").addEventListener("input", () => { state.budget = Math.max(0, Number($("budget").value) || 0); changed("wants"); });
    $("share").addEventListener("click", () => copy($("share"), `${location.origin}${location.pathname}#${Links.toFragment(state)}`, "Link copied"));
    $("copy").addEventListener("click", () => copy($("copy"), $("command").textContent, "Copied"));
    map.leaflet.on("click", (event) => { if (ready.length) choose({ lat: event.latlng.lat, lon: event.latlng.wrap().lng }, true); });
    dark.addEventListener("change", () => { map.setDark(dark.matches); paint(); });
    window.addEventListener("hashchange", start);
    new ResizeObserver(() => map.leaflet.invalidateSize()).observe($("map"));
    try {
      cities = await getJson("examples/cities.json");
      $("cities").replaceChildren(...cities.map((city) => h("button", {
        class: "city", type: "button", "aria-pressed": "false",
        onclick: () => { touched = false; history.replaceState(null, "", location.pathname + location.search); showCity(city); },
      }, city.name)));
      await start();
    } catch (error) {
      $("answer").textContent = "The page didn't load fully. Reload to try again.";
      console.error(error);
    }
  }

  boot();
})();
