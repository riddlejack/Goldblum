/* The hosted demo: the app itself, answered from a saved state. Changes live in this
 * page's memory and go away on reload. site/build.py puts the app's own files beside this one. */
(function () {
  "use strict";

  const message = "This demo is a saved list, so it can't search again. To search today's listings, install Goldblum on your computer.";
  const loaded = fetch("state.bin").then((r) => {
    if (!r.ok) throw new Error("The demo did not load. Try again in a minute.");
    return new Response(r.body.pipeThrough(new DecompressionStream("gzip"))).json();
  });
  let area = null;

  const places = (people) => JSON.stringify(people.map((p) => [p.id, p.modes, p.destinations.map((d) => [d.lat, d.lon, d.days_per_week])]));

  function home(state, id) {
    const row = state.listings.find((l) => l.id === id);
    if (!row) throw new Error("That apartment is not in the demo.");
    return row;
  }

  const marks = (state, row) => ({ marks: structuredClone({ annotation: row.annotation, pipeline: row.pipeline, events: state.events }) });

  async function api(path, options) {
    const state = await loaded;
    const body = options && options.body ? JSON.parse(options.body) : null;
    if (path === "/api/state") return structuredClone(state);
    if (path === "/api/reach") {
      area = area || fetch("reach.json").then((r) => r.json());
      return area;
    }
    if (path === "/api/pipeline") {
      const row = home(state, body.id);
      const { id, note, ...changes } = body;
      if (note !== undefined) row.annotation = { ...row.annotation, note };
      if (changes.stage && changes.stage !== row.pipeline.stage) {
        state.events.unshift({ listing_id: id, occurred_at: new Date().toISOString(), summary: `Stage: ${changes.stage}` });
      }
      Object.assign(row.pipeline, changes);
      const stage = row.pipeline.stage; // the store keeps the two in step the same way
      const was = (row.annotation || {}).status;
      row.annotation = { ...row.annotation, status: stage === "dropped" ? "rejected" : !["found", "verified"].includes(stage) ? "shortlist" : was === "rejected" ? "none" : was };
      return marks(state, row);
    }
    if (path === "/api/picks") {
      const name = /^\W*(.{1,60}?)['’]s picks\b/m.exec(body.message);
      if (!name) throw new Error("That doesn't look like picks from the shared page. They start with a line such as \"Sam's picks\".");
      const codes = [...new Set([...body.message.matchAll(/\[([0-9a-f]{6})\]/g)].map((m) => m[1]))];
      state.picks[name[1]] = codes.map((c) => state.pick_codes[c]).filter(Boolean);
      return { saved: [{ name: name[1], likes: state.picks[name[1]].length, not_found: codes.length - state.picks[name[1]].length }] };
    }
    if (path === "/api/annotation") {
      const row = home(state, body.id);
      row.annotation = { ...row.annotation, status: body.status, note: body.note };
      return marks(state, row);
    }
    if (path === "/api/weights") {
      state.config.weights = body.weights;
      return { saved: true };
    }
    if (path === "/api/config") {
      if (places(body.people) !== places(state.config.people)) throw new Error(`New workplaces need new timetables. ${message}`);
      state.config = body;
      const caps = new Map(body.people.map((p) => [p.id, p.max_minutes]));
      for (const ranking of state.rankings) for (const p of ranking.people) p.max_minutes = caps.get(p.person_id) ?? null;
      return { saved: true };
    }
    if (path === "/api/find") { // the setup form: new limits work here, new people or places would need new timetables
      const { search, people } = state.config;
      const line = (p) => [p.name, (p.destinations[0] || {}).name].join(": ").toLowerCase();
      const asked = body.work.map((w) => w.toLowerCase());
      if (body.people !== people.length || !people.every((p) => asked.some((w) => w.startsWith(`${line(p)}`)))) throw new Error("The demo only has timetables for these three people and workplaces. Change the limits, or install Goldblum to use your own.");
      people.forEach((p) => {
        const minutes = /, (\d+) min,/.exec(body.work.find((w) => w.toLowerCase().startsWith(line(p))));
        p.max_minutes = minutes ? Number(minutes[1]) : null;
        for (const ranking of state.rankings) for (const row of ranking.people) if (row.person_id === p.id) row.max_minutes = p.max_minutes;
      });
      Object.assign(search, { min_bedrooms: body.beds, min_bathrooms: body.baths, budget_per_person: body.budget, max_rent: body.budget === null ? null : body.budget * people.length, move_in_date: body.move_in || null });
      return { running: false };
    }
    throw new Error(message);
  }

  function add(tag, attrs) {
    return new Promise((resolve, reject) => {
      const node = Object.assign(document.createElement(tag), attrs, { onload: resolve, onerror: reject });
      document.head.append(node);
    });
  }

  /* OpenFreeMap's grey map, which welcomes public pages; OpenStreetMap's own tiles only if this browser can't draw it. */
  function basemap(map) {
    if (!document.createElement("canvas").getContext("webgl2")) return false;
    const base = "../vendor/maplibre/";
    add("link", { rel: "stylesheet", href: `${base}maplibre-gl.css` })
      .then(() => add("script", { src: `${base}maplibre-gl.js` }))
      .then(() => add("script", { src: `${base}leaflet-maplibre-gl.js` }))
      .then(() => {
        window.L.maplibreGL({ style: "https://tiles.openfreemap.org/styles/positron", fadeDuration: 0, padding: 0.12 }).addTo(map);
        map.invalidateSize({ pan: false });
        map.fire("moveend"); // the map may have moved while this was loading
      })
      .catch(() => {});
    return true;
  }

  window.GoldblumDemo = { api, basemap, message };
})();
