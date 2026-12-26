(function () {
  "use strict";

  const MODES = ["walk", "bike", "transit", "drive"];
  const STAGES = [
    ["found", "Found"],
    ["verified", "Verified"],
    ["contacted", "Contacted"],
    ["replied", "Replied"],
    ["tour_booked", "Tour booked"],
    ["toured", "Toured"],
    ["applied", "Applied"],
    ["signed", "Signed"],
    ["dropped", "Dropped"],
  ];
  const WEIGHT_META = [
    ["rent", "Lower rent"],
    ["commute", "Short fair commutes"],
    ["bathrooms", "Bathrooms"],
    ["space", "Space / person"],
    ["evidence", "Data completeness"],
  ];

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => [...document.querySelectorAll(sel)];

  let state = {
    listings: [],
    config: {},
    routes: {},
    rankings: [],
    scored: [],
    weightPresets: {},
    events: [],
    status: {},
    searchSummary: {},
    duplicateGroups: [],
    sourceCatalog: [],
    collectionPlan: {},
  };

  let activeTab = "shortlist";
  let scopeFilter = "eligible";
  let activePreset = "balanced";
  let liveWeights = { rent: 8, commute: 9, bathrooms: 6, space: 5, evidence: 4 };
  let capOverrides = {}; // person_id -> minutes (live what-if slider)
  let compareIds = [];
  let expandedIds = new Set();
  let selectedMapId = null;
  let leafletMap = null;
  let markerLayer = null;
  let landmarkLayer = null;
  let mapReady = false;
  let mapFitted = false;
  let zone = null; // the commute area: {people, grid, fields, overlay}, asked for once and only when switched on
  let draftPeople = [];
  const PAGE = 40; // rows drawn at a time: a full search holds hundreds of homes
  let rowLimit = PAGE;
  let mapLimit = PAGE;
  let visibleIds = []; // the shortlist's rows in order, drawn or not
  const demo = window.GoldblumDemo || null; // the hosted demo answers the page's requests itself

  function num(v) {
    if (typeof v === "number" && Number.isFinite(v)) return v;
    if (typeof v === "string" && v.trim() !== "") {
      const n = Number(v);
      if (Number.isFinite(n)) return n;
    }
    return null;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function currencyCode() {
    const c = state.config && state.config.currency;
    return typeof c === "string" && /^[A-Za-z]{3}$/.test(c) ? c.toUpperCase() : "USD";
  }

  function fmtMoney(value) {
    const n = num(value);
    if (n === null) return "Unknown";
    try {
      return new Intl.NumberFormat(undefined, {
        style: "currency",
        currency: currencyCode(),
        maximumFractionDigits: 0,
      }).format(window.GoldblumRank.round(n)); // as the shared page and the terminal round it
    } catch (_) {
      return `${currencyCode()} ${Math.round(n).toLocaleString()}`;
    }
  }

  function residentsCount() {
    const r = num(state.config?.search?.residents);
    if (r && r > 0) return r;
    const p = Array.isArray(state.config?.people) ? state.config.people.length : 0;
    return p || 1;
  }

  const TIER_LABEL = { contact_now: "Contact now", strong_next: "Strong next", watch: "Watch", ruled_out: "Ruled out" };
  const FIELD_LABEL = { sqft: "sq ft", bathrooms: "baths", available_date: "move-in date", pets: "pet policy", rent: "rent" };
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  let commuteScaleMax = 60;

  function fmtDate(value) {
    if (!value) return "";
    const s = String(value).trim();
    if (/^now$/i.test(s)) return "now";
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
    if (!m) return s;
    const label = `${MONTHS[Number(m[2]) - 1]} ${Number(m[3])}`;
    return Number(m[1]) === new Date().getFullYear() ? label : `${label}, ${m[1]}`;
  }

  // "Sunlit Corner Loft · South Loop" -> ["Sunlit Corner Loft", "South Loop"]
  function splitTitle(title) {
    const parts = String(title).split(" · ");
    return [parts[0], parts.slice(1).join(" · ")];
  }

  const stageLabel = (value) => (STAGES.find(([v]) => v === value) || [null, String(value || "").replace(/_/g, " ")])[1];

  // Where an apartment stands, in words: the suggested tier, then the stage it has reached and any tour
  function statusWords(item, cls) {
    const pipe = item.listing.pipeline || {};
    const span = el("span", cls || "row-status");
    span.append(el("span", "tier", TIER_LABEL[item.tier] || String(item.tier).replace(/_/g, " ")));
    const parts = [];
    if (pipe.stage === "tour_booked" && pipe.tour_time) parts.push(`tour booked for ${pipe.tour_time}`);
    else {
      if (pipe.stage && pipe.stage !== "found") parts.push(stageLabel(pipe.stage).toLowerCase());
      if (pipe.tour_time) parts.push(`tour ${pipe.tour_time}`);
    }
    if (parts.length) span.append(document.createTextNode(` · ${parts.join(" · ")}`));
    return span;
  }

  const ACTIVE_STAGES = ["contacted", "replied", "tour_booked", "toured", "applied", "signed"];

  function setScope(scope) {
    scopeFilter = scope;
    $$("[data-scope]").forEach((x) => {
      const on = x.dataset.scope === scope;
      x.classList.toggle("is-active", on);
      x.setAttribute("aria-pressed", String(on));
    });
  }

  function setRangeFill(input) {
    const min = Number(input.min) || 0;
    const max = Number(input.max) || 100;
    input.style.setProperty("--pct", `${((Number(input.value) - min) / (max - min)) * 100}%`);
  }

  function personNames() {
    return new Map((state.config.people || []).map((p) => [String(p.id), p.name || p.id]));
  }

  // A value against its limit (ranking.limit_band): "under" with room, "tight" within 10% of it, "over" past it.
  const TIGHT_SHARE = 0.1;
  function capBand(value, limit) {
    if (value === null || value === undefined || limit === null || limit === undefined || !(limit > 0)) return null;
    if (value > limit) return "over";
    if (value >= limit * (1 - TIGHT_SHARE)) return "tight";
    return "under";
  }

  const pct = (v) => `${Math.max(0, Math.min(100, v * 100))}%`;

  // A meter: the value as a bar (grey under the limit, amber within 10% of it, red past it), the limit a dark tick.
  function meter(value, limit, max, band, cls) {
    const bar = el("span", `meter${cls ? ` ${cls}` : ""}`);
    if (band) bar.dataset.band = band;
    if (value !== null && value !== undefined) {
      const fill = el("span", "meter-fill");
      fill.style.width = pct(value / max);
      bar.append(fill);
    }
    if (limit !== null && limit !== undefined) {
      const tick = el("span", "meter-cap");
      tick.style.left = pct(limit / max);
      bar.append(tick);
    }
    return bar;
  }


  function commuteNote(band, worst, cap, mode) {
    // Counted from the whole minutes shown beside it, so "43 min" against a cap of 45 always says 2
    if (band === "over") return Math.round(worst) > cap ? `${Math.round(Math.round(worst) - cap)} min over` : "just over";
    if (band === "tight") {
      const spare = Math.round(cap - Math.round(worst));
      return spare <= 0 ? "at the cap" : `${spare} min spare`;
    }
    return mode || "";
  }

  // One line per roommate: their worst leg as a bar on a shared scale in the colour of its band, their cap a tick.
  function commuteLines(item) {
    const col = el("div", "commute-col");
    const names = personNames();
    const placed = num(item.listing.lat) !== null;
    if (!placed && names.size) col.append(el("p", "commute-sum", "Not placed on the map, so no commute"));
    else if (!item.commute && names.size) col.append(el("p", "commute-sum", "Commutes not timed yet"));
    (item.commute && item.commute.people ? item.commute.people : []).forEach((pr) => {
      const name = names.get(String(pr.person_id)) || pr.person_id;
      const worst = num(pr.worst_leg_minutes);
      const cap = num(pr.max_minutes);
      const bad = num(pr.bad_day_leg_minutes);
      const miss = worst === null;
      const why = pr.status === "no_trip" ? "no trip found" : "not timed";
      const band = miss ? null : capBand(worst, cap);
      const line = el("div", `commute-line${miss ? " is-miss" : ""}`);
      if (band) line.dataset.band = band;
      line.title = miss
        ? `${name}: ${pr.status === "no_trip" ? "the router found no trip there and back, though it found trips to this workplace from other homes" : "commute not timed"}`
        : `${name}: ${Math.round(worst)} min worst leg by ${pr.best_mode || "best mode"}${cap !== null ? `, cap ${cap} min` : ""}${bad !== null ? `, ${Math.round(bad)} min on a bad day` : ""}`;
      const bar = meter(miss ? null : worst, cap, commuteScaleMax, band, "commute-meter");
      if (bad !== null && !miss && bad > worst) {
        const slow = el("span", "meter-slow");
        slow.style.left = pct(worst / commuteScaleMax);
        slow.style.width = pct(Math.min(bad, commuteScaleMax) / commuteScaleMax - worst / commuteScaleMax);
        bar.append(slow);
      }
      line.append(
        el("span", "commute-name", name),
        bar,
        el("span", "commute-min", miss ? "—" : `${Math.round(worst)} min`),
        el("span", "commute-note", miss ? why : commuteNote(band, worst, cap, pr.best_mode)),
      );
      col.append(line);
    });
    const slowest = badDays(item);
    if (slowest) col.append(slowest);
    if (item.commute_hours_month !== null) {
      const several = (state.config.people || []).length > 1;
      col.append(el("p", "commute-sum", `${Math.round(item.commute_hours_month)} hours a month of commuting${several ? " between you" : ""}`));
    }
    return col;
  }

  // "Bad day: Riley 46, Sam 41 min": the same trips when the timing goes wrong, amber where that breaks a cap
  function badDays(item) {
    const names = personNames();
    const slower = ((item.commute && item.commute.people) || []).filter((p) => p.complete && num(p.bad_day_leg_minutes) !== null && Math.round(p.bad_day_leg_minutes) > Math.round(p.worst_leg_minutes));
    if (!slower.length) return null;
    const line = el("p", "commute-sum", "Bad day: ");
    line.title = "The slowest of several departures around the usual time, for the days a bus is missed";
    slower.forEach((p, i) => {
      const broke = !p.over_cap && num(p.max_minutes) !== null && p.bad_day_leg_minutes > p.max_minutes;
      if (i) line.append(document.createTextNode(", "));
      line.append(el("span", broke ? "is-tight" : "", `${names.get(String(p.person_id)) || p.person_id} ${Math.round(p.bad_day_leg_minutes)}${broke ? " (over)" : ""}`));
    });
    line.append(document.createTextNode(" min"));
    return line;
  }

  function budgetEach() {
    const search = state.config.search || {};
    const res = residentsCount();
    return num(search.budget_per_person) ?? (num(search.max_rent) !== null ? num(search.max_rent) / res : null);
  }

  // Rent each against the budget each, on a scale that keeps the budget tick at 80% of the bar.
  function rentMeter(costEach, cls) {
    const budget = budgetEach();
    const wrap = el("div", `rent-meter${cls ? ` ${cls}` : ""}`);
    if (costEach === null || budget === null) return wrap;
    const band = capBand(costEach, budget);
    const max = Math.max(budget * 1.25, costEach * 1.04);
    wrap.dataset.band = band;
    wrap.append(meter(costEach, budget, max, band, "rent-bar"));
    const diff = Math.round(budget - costEach);
    const note = el("span", "rent-note");
    note.textContent = diff > 0 ? `${fmtMoney(diff)} under budget` : diff === 0 ? "right at budget" : `${fmtMoney(-diff)} over budget`;
    wrap.append(note);
    return wrap;
  }

  function scaleMaxFor(rankings) {
    let worstSeen = 0;
    (rankings || []).forEach((r) => (r.people || []).forEach((pr) => {
      const w = num(pr.worst_leg_minutes);
      if (pr.complete && w !== null) worstSeen = Math.max(worstSeen, w);
    }));
    // Past twice the longest cap every trip is simply too long, so the far tail shares the right-hand edge
    const caps = (state.config.people || []).map((p) => num(p.max_minutes) ?? 40);
    const useful = Math.max(60, 2 * Math.max(0, ...caps));
    return Math.max(60, Math.ceil(Math.min(worstSeen, useful) / 20) * 20);
  }

  function setNotice(msg, tone) {
    const box = $("#notice");
    box.textContent = msg || "";
    box.hidden = !msg;
    if (tone) box.dataset.tone = tone;
    else delete box.dataset.tone;
  }

  const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

  async function api(path, options) {
    if (demo) return demo.api(path, options);
    const resp = await fetch(path, options);
    const text = await resp.text();
    let data = null;
    if (text) {
      try { data = JSON.parse(text); } catch (_) { data = text; }
    }
    if (!resp.ok) {
      const detail = data && typeof data === "object" && (data.error || data.message || data.detail);
      throw new Error(detail || `${resp.status} ${resp.statusText}`);
    }
    return data;
  }

  // ------------------------------------------------------------------ Scores that follow the sliders (the sums are in rank.js)
  const Rank = window.GoldblumRank;
  const SPECS = Rank.SPEC_FIELDS;
  let scoreCache = { key: null, state: null, homes: [] };

  const hourValue = () => num(state.config?.search?.value_of_time_per_hour);
  const nameOf = (item) => splitTitle(item.listing.title || item.listing.address || "Untitled listing")[0];

  function sourceName(id) {
    const source = (state.config.sources || []).find((s) => s.id === id);
    return (source && source.name) || id || "another site";
  }

  // One row per home, in rank order. A home listed on several sites appears once and carries its copies in also_on.
  function computeHomes() {
    const key = JSON.stringify([liveWeights, capOverrides, hourValue()]);
    if (scoreCache.state === state && scoreCache.key === key) return scoreCache.homes;
    const homes = Rank.scoreAll(state, { weights: liveWeights, caps: capOverrides }).filter((x) => x.group_lead === x.listing_id);
    homes.forEach((item, i) => { item.rank = i + 1; Object.assign(item, explain(item)); });
    scoreCache = { key, state, homes };
    return homes;
  }

  // Why a home ranks where it does, in words, and what to check. flags holds the warnings a row doesn't already draw.
  function explain(item) {
    const row = item.listing;
    const { commute, excluded, cost_per_person: each } = item;
    const search = state.config.search || {};
    const people = state.config.people || [];
    const res = residentsCount();
    const budget = budgetEach();
    const reasons = [];
    const warnings = [];
    const amenities = row.amenities || [];
    if (amenities.includes("Income-restricted")) warnings.push("Income limits: only for renters who qualify");
    if (amenities.includes("Waiting list")) warnings.push("Waiting list, not open now");
    if (amenities.includes("Room in a shared home")) warnings.push("One room, not the whole home");
    const flags = [...warnings];
    if (item.price_flag) warnings.push(item.price_flag.note);
    if (row.concession_months && each !== null && num(row.rent)) {
      const months = num(row.concession_months);
      reasons.push(`${fmtMoney(each)} each after ${months} ${months === 1 ? "month" : "months"} free`);
    } else if (each !== null && budget !== null) {
      const diff = budget - each;
      if (diff >= 50) reasons.push(`${fmtMoney(diff)} each under budget`);
      else if (diff < 0) warnings.push(`${fmtMoney(-diff)} each over budget`);
    }
    if (commute && commute.over_cap_count > 0) {
      const names = personNames();
      const over = commute.people.filter((p) => p.over_cap).map((p) => `${names.get(String(p.person_id)) || p.person_id} (${Math.round(p.worst_leg_minutes)} min)`);
      warnings.push(`Over the cap for ${over.join(", ")}`);
    } else if (commute && (commute.no_trip_people || []).length) {
      const names = personNames();
      warnings.push(`No trip found for ${commute.no_trip_people.map((id) => names.get(String(id)) || id).join(", ")}`);
    } else if (commute && commute.complete) {
      const worst = Math.round(worstLeg(item));
      reasons.push(people.length > 1 ? `All ${people.length} under their caps, worst ${worst} min` : `Under the cap at ${worst} min`);
    }
    if (num(row.bathrooms) !== null && res >= 2 && num(row.bathrooms) >= res) reasons.push(`${row.bathrooms} baths for ${res} people`);
    else if (excluded.includes("bathrooms")) {
      warnings.push(`Only ${row.bathrooms} baths, brief asks ${search.min_bathrooms}`);
      flags.push(warnings[warnings.length - 1]);
    }
    if (num(row.sqft) !== null && num(row.sqft) / res >= 420) reasons.push(`${Math.round(num(row.sqft) / res)} sq ft each`);
    if ((row.pipeline || {}).live_status === "unavailable") { warnings.push("Flagged unavailable"); flags.push("Flagged unavailable"); }
    if (item.needs_check.length) warnings.push(`Verify the ${item.needs_check.map((f) => FIELD_LABEL[f] || f.replace(/_/g, " ")).join(", ")}`);
    return { reasons: reasons.slice(0, 3), warnings: warnings.slice(0, 4), flags };
  }

  // The longest typical trip anyone makes from this home, or null while somebody's is unknown
  function worstLeg(item) {
    return item.commute && item.commute.complete ? Math.max(...item.commute.people.map((p) => num(p.worst_leg_minutes) || 0)) : null;
  }

  // Taken out by hand, or gone from its site
  function isDropped(item) {
    const pipe = item.listing.pipeline || {};
    return pipe.stage === "dropped" || pipe.live_status === "unavailable" || (item.listing.annotation || {}).status === "rejected";
  }

  const passesSpecs = (item) => !item.excluded.some((k) => k === "rent" || SPECS.includes(k));

  // ------------------------------------------------------------------ Load & Render All
  async function loadState(opts = {}) {
    try {
      const payload = await api("/api/state");
      state = {
        listings: payload.listings || [],
        config: payload.config || {},
        routes: payload.routes || {},
        commuteProblem: payload.commute_problem || "",
        rankings: payload.rankings || [],
        scored: payload.scored || [],
        weightPresets: payload.weight_presets || {},
        events: payload.events || [],
        status: payload.status || {},
        searchSummary: payload.search_summary || {},
        duplicateGroups: payload.duplicate_groups || [],
        sourceCatalog: payload.source_catalog || [],
        collectionPlan: payload.collection_plan || {},
      };
      if (state.config.weights && !opts.keepWeights) {
        liveWeights = { ...liveWeights, ...state.config.weights };
      }
      if (!compareIds.length && state.listings.length) {
        compareIds = computeHomes().filter((x) => x.passes && !x.price_flag && !x.held).slice(0, 3).map((x) => x.listing.id);
      }
      const cityMatch = /^(.*?)\s*\((.+)\)\s*$/.exec(state.config.city || "");
      const cityEl = $("#header-city");
      cityEl.replaceChildren();
      if (cityMatch) cityEl.append(document.createTextNode(`${cityMatch[1]} `), el("span", "quiet", `· ${cityMatch[2]}`));
      else cityEl.textContent = state.config.city || "Any city";
      renderSourceSelect();
      renderWeightsDrawer();
      renderCapsStrip();
      renderHourValue();
      renderZoneSelect();
      renderShortlist();
      renderCompare();
      renderPipeline();
      if (!opts.preserveForms) {
        renderBriefForm();
        renderHouseholdForm();
      }
      renderSourcesPanel();
      if (activeTab === "map") ensureMap();
      else if (mapReady) updateMapMarkers();
      if (!state.config.city && !state.listings.length && !runActive && !startSkipped) openStart();
    } catch (err) {
      setNotice(`Could not load workspace: ${err.message}`, "error");
    }
  }

  function switchTab(tab) {
    activeTab = tab;
    $$(".tab-btn").forEach((b) => {
      const on = b.dataset.tab === tab;
      b.classList.toggle("is-active", on);
      b.setAttribute("aria-selected", String(on));
    });
    $$(".tab-panel").forEach((p) => { p.hidden = p.dataset.panel !== tab; });
    if (location.hash.slice(1) !== tab) history.replaceState(null, "", `#${tab}`);
    if (tab === "map") ensureMap();
    if (tab === "compare") renderCompare();
    if (tab === "pipeline") renderPipeline();
  }

  function renderSourceSelect() {
    const sel = $("#source-select");
    const prev = sel.value;
    const sources = [...new Set(state.listings.map((l) => l.source).filter(Boolean))].sort();
    sel.replaceChildren(el("option", "", "All"));
    sel.firstChild.value = "";
    sources.forEach((s) => {
      const o = el("option", "", sourceName(s));
      o.value = s;
      sel.append(o);
    });
    sel.value = sources.includes(prev) ? prev : "";
  }

  function renderWeightsDrawer() {
    const grid = $("#weights-grid");
    grid.replaceChildren();
    WEIGHT_META.forEach(([key, label]) => {
      const wrap = el("label", "weight-item");
      const head = el("span", "weight-item-head");
      const valSpan = el("span", "", String(liveWeights[key] ?? 5));
      head.append(el("span", "weight-item-label", label), valSpan);
      const slider = document.createElement("input");
      slider.type = "range";
      slider.min = "0";
      slider.max = "10";
      slider.step = "1";
      slider.value = String(liveWeights[key] ?? 5);
      slider.className = "range";
      setRangeFill(slider);
      slider.addEventListener("input", () => {
        liveWeights[key] = Number(slider.value);
        valSpan.textContent = slider.value;
        setRangeFill(slider);
        activePreset = "custom";
        $$("#preset-bar .choice").forEach((b) => b.setAttribute("aria-checked", "false"));
        rerank();
      });
      wrap.append(head, slider);
      grid.append(wrap);
    });
  }

  function renderCapsStrip() {
    const people = state.config.people || [];
    const strip = $("#caps-strip");
    const items = $("#caps-items");
    items.replaceChildren();
    if (!people.length || !state.rankings.length) {
      strip.hidden = true;
      return;
    }
    strip.hidden = false;
    commuteScaleMax = scaleMaxFor(state.rankings);
    const max = commuteScaleMax;
    people.forEach((p) => {
      const baseCap = num(p.max_minutes) ?? 40;
      const cur = capOverrides[p.id] !== undefined ? capOverrides[p.id] : baseCap;
      const box = el("div", `cap-control${cur !== baseCap ? " is-changed" : ""}`);
      const head = el("div", "cap-head");
      const val = el("span", "cap-val", `${cur} min`);
      const hit = el("span", "cap-hit");
      hit.dataset.person = String(p.id);
      head.append(el("span", "cap-name", p.name || p.id), val, hit);

      // The cap as a line you drag across a strip of dots, one per apartment that passes budget and specs
      const plot = el("div", "cap-plot");
      const past = el("span", "cap-past");
      const line = el("span", "cap-line");
      const dots = el("div", "cap-dots");
      dots.dataset.person = String(p.id);
      const place = (v) => {
        past.style.left = pct(v / max);
        line.style.left = pct(v / max);
      };
      place(cur);
      const range = document.createElement("input");
      range.type = "range";
      range.className = "cap-range";
      range.min = "0";
      range.max = String(max);
      range.step = "1";
      range.value = String(cur);
      range.setAttribute("aria-label", `${p.name || p.id}’s commute cap in minutes`);
      range.addEventListener("input", () => {
        if (Number(range.value) < 10) range.value = "10";
        const v = Number(range.value);
        capOverrides[p.id] = v;
        val.textContent = `${v} min`;
        box.classList.toggle("is-changed", v !== baseCap);
        place(v);
        $("#reset-caps-btn").hidden = false;
        rerank();
      });
      plot.append(el("span", "cap-axis"), past, dots, line, range);
      const more = el("button", "cap-stretch");
      more.type = "button";
      more.dataset.person = String(p.id);
      more.hidden = true;
      more.addEventListener("click", () => {
        range.value = String(Math.min(max, Number(range.value) + Number(more.dataset.minutes)));
        range.dispatchEvent(new Event("input"));
      });
      box.append(head, plot, more);
      items.append(box);
    });
    const axis = el("div", "cap-ticks");
    axis.setAttribute("aria-hidden", "true");
    const step = max > 100 ? 40 : max > 60 ? 20 : 15;
    const marks = [];
    for (let t = 0; t < max * 0.78; t += step) marks.push(t);
    for (const t of [...marks, max]) {
      const tick = el("span", "", t === max ? `${t} min` : String(t));
      tick.style.left = pct(t / max);
      axis.append(tick);
    }
    items.append(axis);
    $("#reset-caps-btn").hidden = Object.keys(capOverrides).length === 0;
  }

  // Redraw at most once a frame while a slider moves
  let frame = 0;
  function rerank() {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      renderShortlist();
      if (activeTab === "compare") renderCompare();
      if (activeTab === "map") updateMapMarkers();
    });
  }

  function renderHourValue() {
    const has = (state.config.people || []).length > 0;
    $("#hour-sec").hidden = !has;
    const input = $("#hour-input");
    if (document.activeElement !== input) input.value = hourValue() ?? "";
    try {
      $("#hour-currency").textContent = new Intl.NumberFormat(undefined, { style: "currency", currency: currencyCode() }).formatToParts(0).find((x) => x.type === "currency").value;
    } catch (_) { $("#hour-currency").textContent = currencyCode(); }
    $("#sort-true").hidden = hourValue() === null;
    if (hourValue() === null && $("#sort-select").value === "true") $("#sort-select").value = "score";
  }

  // Dots for every apartment that passes budget and specs, at each roommate's worst leg, coloured by their cap
  function renderCapDots(scored) {
    const candidates = scored.filter((item) => !item.excluded.some((k) => k !== "commute"));
    $$(".cap-dots").forEach((box) => {
      const pid = box.dataset.person;
      box.replaceChildren();
      const pts = [];
      candidates.forEach((item) => {
        const pr = item.commute && (item.commute.people || []).find((x) => String(x.person_id) === pid);
        const w = pr && pr.complete ? num(pr.worst_leg_minutes) : null;
        if (w !== null) pts.push({ w, cap: num(pr.max_minutes), item });
      });
      pts.sort((a, b) => a.w - b.w);
      const lanes = [-Infinity, -Infinity, -Infinity]; // the last dot in each of three rows, so close ones stack
      const near = commuteScaleMax / 32;
      const dots = document.createDocumentFragment();
      pts.forEach((pt) => {
        let level = lanes.findIndex((w) => pt.w - w >= near);
        if (level < 0) level = 2;
        lanes[level] = pt.w;
        const dot = el("span", "cap-dot");
        dot.dataset.band = capBand(pt.w, pt.cap) || "under";
        dot.style.left = pct(pt.w / commuteScaleMax);
        dot.style.setProperty("--level", String(level));
        dot.title = `${nameOf(pt.item)}: ${Math.round(pt.w)} min`;
        dots.append(dot);
      });
      box.append(dots);
    });
  }

  function renderShortlist() {
    const scored = computeHomes();
    // Update sieve numbers live (including cap slider changes!)
    // The same counting as find.tally, so the terminal, watch and this page give one answer.
    let afterBudget = 0, afterSpecs = 0, noTrip = 0, dropped = 0, untimed = 0, passing = 0;
    scored.forEach((item) => {
      const ex = new Set(item.excluded);
      if (!ex.has("rent")) {
        afterBudget += 1;
        if (!SPECS.some((k) => ex.has(k))) {
          afterSpecs += 1;
          if (ex.has("commute")) noTrip += item.commute.over_cap_count ? 0 : 1;
          else if (isDropped(item)) dropped += 1;
          else if (item.passes) passing += 1;
          else untimed += 1;
        }
      }
    });
    // The sieve in words: what each limit removed, in order, so the arithmetic adds up to the headline
    const headline = $("#sieve-headline");
    headline.textContent = scored.length
      ? `${passing.toLocaleString()} of ${scored.length.toLocaleString()} homes ${passing === 1 ? "passes" : "pass"} every limit`
      : "No listings yet";
    const sieve = $("#sieve-line");
    sieve.replaceChildren();
    const cuts = [
      [scored.length - afterBudget, "over budget"],
      [afterBudget - afterSpecs, "short on specs"],
      [afterSpecs - passing - untimed - dropped - noTrip, "over a commute cap"],
      [noTrip, "with no trip found"],
      [dropped, "dropped or off the market"],
    ].filter(([n]) => n > 0);
    if (scored.length && cuts.length) {
      cuts.forEach(([n, label], i) => {
        if (i) sieve.append(document.createTextNode(i === cuts.length - 1 ? " and " : ", "));
        sieve.append(el("b", "", String(n)), document.createTextNode(` ${label}`));
      });
      sieve.append(document.createTextNode("."));
      const ads = state.listings.length - scored.length;
      if (ads > 0) sieve.append(document.createTextNode(` ${ads} more ${ads === 1 ? "ad was a copy" : "ads were copies"} of ${ads === 1 ? "a home" : "homes"} already here.`));
    } else if (scored.length) {
      sieve.textContent = untimed ? "Nothing is ruled out by the budget or the specs." : "Nothing is ruled out by the budget, the specs or a commute cap.";
    }
    if (untimed) {
      sieve.prepend(el("b", "", untimed.toLocaleString()), document.createTextNode(` more ${untimed === 1 ? "has" : "have"} no commute time yet. `));
    }
    const budgetPP = budgetEach();
    const presetLabel = { balanced: "Balanced", commute: "Commute first", space: "Space & baths", budget: "Lowest cost", custom: "your weights" }[activePreset] || "Balanced";
    const cityName = String(state.config.city || "Any city").replace(/\s*\(.*\)\s*$/, "");
    $("#lede-sub").textContent = [
      cityName,
      `${residentsCount()} ${residentsCount() === 1 ? "person" : "roommates"}${budgetPP !== null ? ` at ${fmtMoney(budgetPP)} each` : ""}`,
      `ranked ${activePreset === "custom" ? "by your weights" : presetLabel}`,
    ].join(" · ");
    $("#side-state").textContent = (activePreset === "custom" ? "Your weights" : presetLabel) + (Object.keys(capOverrides).length ? " · caps edited" : "");
    renderKeyNumbers(scored);

    // How many otherwise-passing listings each roommate's cap rules out, live with the caps
    commuteScaleMax = scaleMaxFor(state.rankings);
    $$(".cap-hit").forEach((node) => {
      const pid = node.dataset.person;
      const n = scored.filter((item) => {
        if (!passesSpecs(item)) return false;
        const pr = item.commute && (item.commute.people || []).find((x) => String(x.person_id) === pid);
        return Boolean(pr && pr.over_cap);
      }).length;
      node.textContent = n ? `rules out ${n}` : "rules out none";
      node.classList.toggle("is-hit", n > 0);
    });
    renderCapDots(scored);
    $$(".cap-stretch").forEach((node) => {
      const more = Rank.stretch(scored, node.dataset.person);
      node.hidden = !more;
      if (!more) return;
      node.dataset.minutes = String(more.minutes);
      node.textContent = `${more.minutes} more minutes adds ${more.homes} ${more.homes === 1 ? "home" : "homes"}`;
    });

    // Filter. Each scope's count honours the same search, source and checkboxes, so the tabs say what they hold.
    const q = $("#search-input").value.trim().toLowerCase();
    const src = $("#source-select").value;
    const keepUnknown = $("#unknown-input").checked;
    const hideRejected = $("#hide-rejected-input").checked;
    const sortMode = $("#sort-select").value;
    const inScope = (item, scope) => {
      const l = item.listing;
      const pipe = l.pipeline || {};
      const ann = l.annotation || {};
      if (hideRejected && (pipe.stage === "dropped" || ann.status === "rejected")) return false;
      if (scope === "eligible" && (!item.eligible || isDropped(item))) return false;
      if (scope === "shortlist" && ann.status !== "shortlist" && !ACTIVE_STAGES.includes(pipe.stage)) return false;
      if (!keepUnknown && item.needs_check.length > 0) return false;
      if (src && l.source !== src && !item.also_on.some((c) => c.source === src)) return false;
      if (q) {
        const hay = [l.title, l.address, l.unit, sourceName(l.source), ...item.also_on.map((c) => sourceName(c.source)), ...(l.amenities || [])].filter(Boolean).join(" ").toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    };
    ["eligible", "all", "shortlist"].forEach((scope) => { $(`#scope-n-${scope}`).textContent = String(scored.filter((item) => inScope(item, scope) && (scope !== "eligible" || item.passes)).length); });
    let visible = scored.filter((item) => inScope(item, scopeFilter));

    if (sortMode === "rent") visible.sort((a, b) => (a.effective_monthly_cost ?? 1e9) - (b.effective_monthly_cost ?? 1e9));
    else if (sortMode === "true") visible.sort((a, b) => (a.true_monthly_cost ?? 1e9) - (b.true_monthly_cost ?? 1e9));
    else if (sortMode === "sqft") visible.sort((a, b) => (num(b.listing.sqft) ?? -1) - (num(a.listing.sqft) ?? -1));
    else if (sortMode === "commute") {
      visible.sort((a, b) => (worstLeg(a) ?? 999) - (worstLeg(b) ?? 999));
    } else if (sortMode === "newest") {
      const pr = { new: 0, changed: 1, unchanged: 2 };
      visible.sort((a, b) => (pr[(a.listing.change || {}).kind] ?? 2) - (pr[(b.listing.change || {}).kind] ?? 2));
    }

    if (scopeFilter === "eligible") visible = [...visible.filter((x) => x.passes), ...visible.filter((x) => !x.passes)]; // Not timed comes last, however it is sorted

    const rc = $("#route-context");
    const noTimetable = ((state.routes && state.routes.warnings) || []).find((w) => /^No public transport was found/.test(w));
    if (state.commuteProblem || (untimed && noTimetable)) {
      rc.hidden = false;
      rc.textContent = `${state.commuteProblem || noTimetable} Homes without a commute time are listed last and are not counted as passing.`
        + (state.commuteProblem ? " Refresh to try again." : "");
    } else if (state.routes && state.routes.status === "stale") {
      rc.hidden = false;
      rc.textContent = state.routes.message || "Commutes are out of date. Open Brief & sources and compute routes again.";
    } else {
      rc.hidden = true;
    }
    $("#caps-note").textContent = Object.keys(capOverrides).length
      ? "A preview: these caps aren’t saved. Set them for good under Brief & sources."
      : "Each dot is a home that passes budget and specs, at that person’s longest trip. Drag a cap to try it.";

    const activeCount = state.listings.filter((l) => ACTIVE_STAGES.includes((l.pipeline || {}).stage)).length;
    $("#top-refresh-btn").disabled = runActive;
    $("#pipeline-count").textContent = String(activeCount);
    $("#compare-count").textContent = String(compareIds.length);
    $("#ledger").classList.toggle("is-empty", visible.length === 0);

    // Redrawing replaces the button that was just pressed, so put the keyboard back on its successor
    const stack = $("#listing-stack");
    const held = stack.contains(document.activeElement) && document.activeElement.dataset.key ? document.activeElement : null;
    const back = held && [held.closest("[data-listing]").dataset.listing, held.dataset.key];
    visibleIds = visible.map((item) => item.listing_id);
    const rows = document.createDocumentFragment();
    visible.slice(0, rowLimit).forEach((item, i) => {
      if (scopeFilter === "eligible" && !item.passes && (!i || visible[i - 1].passes)) {
        const waiting = visible.length - i;
        rows.append(el("p", "stack-divider", `${waiting.toLocaleString()} ${waiting === 1 ? "home fits" : "homes fit"} your other limits but ${waiting === 1 ? "has" : "have"} no commute time yet`));
      }
      rows.append(buildListingCard(item));
    });
    stack.replaceChildren(rows);
    if (back) {
      const again = stack.querySelector(`[data-listing="${CSS.escape(back[0])}"] [data-key="${back[1]}"]`);
      if (again) again.focus({ preventScroll: true });
    }
    const left = visible.length - rowLimit;
    $("#more-rows").hidden = left <= 0;
    $("#more-note").textContent = `Showing ${Math.min(rowLimit, visible.length)} of ${visible.length.toLocaleString()}`;
    $("#more-btn").textContent = `Show ${Math.min(PAGE, Math.max(left, 0))} more`;
    $("#empty-state").hidden = visible.length > 0;
    if (!visible.length) renderEmptyState(scored, inScope);
  }

  // The four numbers an apartment hunter asks first, each pointing at the apartment that holds it
  function renderKeyNumbers(scored) {
    const passing = scored.filter((x) => x.passes && !isDropped(x));
    const box = $("#keynums");
    box.replaceChildren();
    const pick = (list, value, dir) => list.filter((it) => value(it) !== null).sort((a, b) => (dir === "min" ? value(a) - value(b) : value(b) - value(a)))[0] || null;
    const res = residentsCount();
    const cheapest = pick(passing.filter((it) => !it.price_flag && !it.held), (it) => it.cost_per_person, "min");
    const quickest = pick(passing, worstLeg, "min");
    const roomiest = pick(passing, (it) => (num(it.listing.sqft) !== null ? num(it.listing.sqft) / res : null), "max");
    const tours = scored.filter((it) => (it.listing.pipeline || {}).tour_time && (it.listing.pipeline || {}).stage === "tour_booked");
    const cells = [
      ["Lowest passing rent", cheapest ? `${fmtMoney(cheapest.cost_per_person)}` : "—", cheapest ? " each" : "", cheapest],
      ["Shortest worst commute", quickest ? `${Math.round(worstLeg(quickest))}` : "—", quickest ? " min" : "", quickest],
      ["Most room each", roomiest ? `${Math.round(num(roomiest.listing.sqft) / res).toLocaleString()}` : "—", roomiest ? " sq ft" : "", roomiest],
      ["Next tour", tours.length ? tours[0].listing.pipeline.tour_time : "None booked", "", tours[0] || null],
    ];
    cells.forEach(([label, value, unit, it]) => {
      const cell = el(it ? "button" : "div", "keynum");
      if (it) {
        cell.type = "button";
        cell.title = `Show ${nameOf(it)}`;
        cell.addEventListener("click", () => focusCard(it.listing.id));
      }
      const v = el("span", `keynum-value${it ? "" : " is-none"}`);
      v.append(document.createTextNode(value));
      if (unit) v.append(el("span", "keynum-unit", unit));
      cell.append(el("span", "keynum-label", label), v, el("span", "keynum-sub", it ? nameOf(it) : label === "Next tour" ? "Book one in a row’s details" : "Not known yet"));
      box.append(cell);
    });
  }

  function focusCard(id) {
    if (!visibleIds.includes(id)) {
      $("#search-input").value = "";
      $("#source-select").value = "";
      setScope("all");
      renderShortlist();
    }
    if (visibleIds.indexOf(id) >= rowLimit) {
      rowLimit = visibleIds.indexOf(id) + 1;
      renderShortlist();
    }
    const card = document.querySelector(`[data-listing="${CSS.escape(id)}"]`);
    if (!card) return;
    card.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
    card.classList.remove("is-flash");
    void card.offsetWidth;
    card.classList.add("is-flash");
  }

  // An empty view says why it is empty and offers the smallest change that would show something
  function renderEmptyState(scored, inScope) {
    const title = $("#empty-title");
    const msg = $("#empty-message");
    const actions = $("#empty-actions");
    actions.replaceChildren();
    const button = (label, cls, fn) => {
      const b = el("button", `btn ${cls} btn-sm`, label);
      b.type = "button";
      b.addEventListener("click", fn);
      actions.append(b);
    };
    const showAll = () => {
      setScope("all");
      renderShortlist();
    };
    if (!scored.length) {
      title.textContent = "No listings yet";
      msg.textContent = "Say what you need and where everyone works, and Goldblum looks through the rental sites for you. You can also add a local property manager or import a file of listings.";
      button("Start a search", "btn-ink", openStart);
      button("Open brief & sources", "btn-quiet", () => switchTab("brief"));
      return;
    }
    const names = personNames();
    // Only apartments the search and filters would show: a cap is no reason when the search box is
    const capMisses = scored.filter((it) => it.excluded.length === 1 && it.excluded[0] === "commute" && it.commute && inScope(it, "all"));
    if (scopeFilter === "eligible" && capMisses.length) {
      const over = (it) => it.commute.people.filter((p) => p.over_cap).map((p) => ({ id: p.person_id, by: num(p.worst_leg_minutes) - num(p.max_minutes), worst: num(p.worst_leg_minutes) }));
      const closest = capMisses.map((it) => ({ it, legs: over(it) })).sort((a, b) => a.legs.reduce((s, x) => s + x.by, 0) - b.legs.reduce((s, x) => s + x.by, 0))[0];
      const who = closest.legs.map((x) => `${names.get(String(x.id)) || x.id}’s cap by ${Math.round(x.by)} min`).join(" and ");
      title.textContent = "Nothing passes every limit right now";
      msg.textContent = `${capMisses.length} ${capMisses.length === 1 ? "apartment passes" : "apartments pass"} budget and specs but ${capMisses.length === 1 ? "breaks" : "break"} a commute cap. The closest is ${splitTitle(closest.it.listing.title || "")[0]}, over ${who}.`;
      const raise = closest.legs.map((x) => `${names.get(String(x.id)) || x.id} to ${Math.ceil(x.worst)} min`).join(", ");
      button(`Raise ${raise}`, "btn-ink", () => {
        closest.legs.forEach((x) => { capOverrides[x.id] = Math.ceil(x.worst); });
        renderCapsStrip();
        renderShortlist();
        renderCompare();
      });
      button("Show all listings", "btn-quiet", showAll);
      return;
    }
    title.textContent = "Nothing matches this view";
    const narrowed = Boolean($("#search-input").value.trim() || $("#source-select").value || !$("#unknown-input").checked);
    if (narrowed) {
      msg.textContent = "No apartment here matches the search, the source or the unknown-facts setting.";
      button("Clear the search and filters", "btn-ink", () => {
        $("#search-input").value = "";
        $("#source-select").value = "";
        $("#unknown-input").checked = true;
        renderShortlist();
      });
      return;
    }
    msg.textContent = {
      shortlist: "Nothing is shortlisted yet. Set an apartment’s stage to Contacted or later in its details, and it shows up here.",
      eligible: "No apartment passes the budget and the specs. Show all listings to see what each one misses.",
    }[scopeFilter] || "Every listing is dropped or rejected. Untick Hide dropped to see them.";
    if (scopeFilter !== "all") button("Show all listings", "btn-ink", showAll);
  }

  // "Also on Rentable $3,100": the same home on other sites, each with its own rent
  function alsoOn(item) {
    const line = el("p", "card-also");
    const add = (copies, label) => copies.forEach((copy, i) => {
      if (i) line.append(document.createTextNode(", "));
      const text = label(copy, i);
      if (!copy.url) { line.append(document.createTextNode(text)); return; }
      const link = el("a", "", text);
      link.href = copy.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      line.append(link);
    });
    const elsewhere = item.also_on.filter((c) => c.source !== item.listing.source);
    const reposts = item.also_on.filter((c) => c.source === item.listing.source);
    if (elsewhere.length) {
      line.append(document.createTextNode("Also on "));
      add(elsewhere, (copy) => {
        const rent = num(copy.rent) ?? num(copy.effective_monthly_cost);
        return `${sourceName(copy.source)}${rent !== null ? ` ${fmtMoney(rent)}` : ""}`;
      });
      if (reposts.length) line.append(document.createTextNode(". "));
    }
    if (reposts.length) {
      line.append(document.createTextNode(`Posted ${reposts.length + 1} times on ${sourceName(item.listing.source)}: `));
      add(reposts.slice(0, 5), (copy, i) => `ad ${i + 2}`);
      if (reposts.length > 5) line.append(document.createTextNode(` and ${reposts.length - 5} more`));
    }
    return line;
  }

  function buildListingCard(item) {
    const l = item.listing;
    const pipe = l.pipeline || {};
    const card = el("article", "listing-card");
    card.dataset.tier = item.tier;
    card.dataset.listing = l.id;

    const mainRow = el("div", "card-main-row");

    // Rank, and the score under it
    const rankCol = el("div", "rank-col");
    rankCol.title = `Rank ${item.rank}. Score ${item.score} of 100, with ${item.coverage}% of the facts known`;
    rankCol.append(el("span", "rank-n", String(item.rank)), el("span", "rank-score", String(item.score)));

    // The apartment: its name and neighbourhood, where it's listed, the room, and anything to check
    const body = el("div", "card-body");
    const [name, hood] = splitTitle(l.title || l.address || "Untitled listing");
    const title = el("h3", "card-title");
    title.append(el("span", "card-name", name));
    if (hood) title.append(el("span", "hood", hood));
    body.append(title);
    const street = String(l.address || "").split(",")[0].trim().toLowerCase();
    const addrParts = [street && name.toLowerCase().startsWith(street) ? null : l.address, l.unit ? `Unit ${String(l.unit).replace(/^(unit|apt\.?|#)\s*/i, "")}` : null, l.source ? `via ${sourceName(l.source)}` : null].filter(Boolean);
    if (addrParts.length) body.append(el("p", "card-addr", addrParts.join(" · ")));
    if (item.also_on.length) body.append(alsoOn(item));

    // The facts; one the listing doesn't give is said in amber, so it's checked on the tour
    const needs = new Set(item.needs_check);
    const bd = num(l.bedrooms);
    const ba = num(l.bathrooms);
    const sq = num(l.sqft);
    const specs = el("p", "card-specs");
    const spec = (text, unknown) => specs.append(el("span", unknown ? "spec spec-unknown" : "spec", text));
    spec(`${bd ?? "?"} bd · ${ba ?? "?"} ba`, bd === null || ba === null);
    spec(sq !== null ? `${Math.round(sq).toLocaleString()} sq ft` : "Sq ft unknown", sq === null);
    if (l.available_date) {
      const when = fmtDate(l.available_date);
      spec(when === "now" ? "Available now" : `From ${when}`);
    } else if (needs.has("available_date")) spec("Move-in date unknown", true);
    if (l.pets === true) spec("Pets ok"); else if (l.pets === false) spec("No pets"); else if (needs.has("pets")) spec("Pets unknown", true);
    if (l.parking === true) spec("Parking");
    body.append(specs);
    if (item.flags.length) body.append(el("p", "card-flags", item.flags.join(" · ")));
    if (item.price_flag) body.append(el("p", "card-flags", item.price_flag.note));
    if (item.beaten_by) {
      const line = el("p", "card-beaten", `Better on this list: ${item.beaten_by.sentence} `);
      const go = el("button", "text-btn", "Show it");
      go.type = "button";
      go.dataset.key = "beaten";
      go.addEventListener("click", () => focusCard(String(item.beaten_by.listing_id)));
      line.append(go);
      body.append(line);
    }

    // Rent each against the budget each
    const priceCol = el("div", "price-col");
    const priceMain = el("div", "price-main");
    if (item.cost_per_person !== null) priceMain.append(document.createTextNode(fmtMoney(item.cost_per_person)), el("span", "per", "each"));
    else priceMain.textContent = "Rent unknown";
    priceCol.append(priceMain);
    if (item.effective_monthly_cost !== null) {
      const fees = num(l.monthly_fees);
      priceCol.append(el("div", "price-sub", `${fmtMoney(item.effective_monthly_cost)}/mo ${fees ? `incl. ${fmtMoney(fees)} fees` : "in all"}`));
      const months = num(l.concession_months);
      if (months && num(l.rent) !== null) {
        const base = el("div", "price-sub");
        base.append(document.createTextNode(`${months} ${months === 1 ? "month" : "months"} free on `), el("s", "", fmtMoney(l.rent)));
        priceCol.append(base);
      }
    }
    priceCol.append(rentMeter(item.cost_per_person));
    if (item.true_monthly_cost !== null) {
      const real = el("div", "price-sub price-true", `${fmtMoney(item.true_monthly_cost)}/mo with commuting`);
      real.title = `${fmtMoney(item.effective_monthly_cost)} rent plus ${Math.round(item.commute_hours_month)} hours a month at ${fmtMoney(hourValue())} an hour`;
      priceCol.append(real);
    }

    mainRow.append(rankCol, body, commuteLines(item), priceCol);
    card.append(mainRow);

    // The foot: where it stands, in words, and the two things to do from the list
    const foot = el("div", "card-foot");
    foot.append(statusWords(item));
    const actions = el("span", "card-actions");
    const isCompared = compareIds.includes(l.id);
    const cmp = el("label", "check compare-check");
    const cmpBox = document.createElement("input");
    cmpBox.type = "checkbox";
    cmpBox.checked = isCompared;
    cmpBox.dataset.key = "compare";
    cmpBox.setAttribute("aria-label", `Compare ${name}`);
    cmpBox.addEventListener("change", () => {
      if (!cmpBox.checked) compareIds = compareIds.filter((id) => id !== l.id);
      else if (compareIds.length < 4) compareIds.push(l.id);
      else {
        cmpBox.checked = false;
        setNotice("You can compare up to four apartments at once. Untick one first.", "warning");
        return;
      }
      renderShortlist();
      renderCompare();
    });
    cmp.append(cmpBox, el("span", "", "Compare"));

    const isExpanded = expandedIds.has(l.id);
    const detBtn = el("button", "text-btn", isExpanded ? "Hide details" : "Details");
    detBtn.type = "button";
    detBtn.dataset.key = "details";
    detBtn.setAttribute("aria-label", `${isExpanded ? "Hide details of" : "Details of"} ${name}`);
    detBtn.setAttribute("aria-expanded", String(isExpanded));
    detBtn.addEventListener("click", () => {
      if (expandedIds.has(l.id)) expandedIds.delete(l.id);
      else expandedIds.add(l.id);
      renderShortlist();
    });
    actions.append(cmp, detBtn);
    foot.append(actions);
    card.append(foot);

    if (isExpanded) card.append(buildCardDrawer(item));
    return card;
  }

  function buildCardDrawer(item) {
    const l = item.listing;
    const pipe = l.pipeline || {};
    const ann = l.annotation || {};
    const peopleCfg = new Map((state.config.people || []).map((p) => [String(p.id), p]));
    const drawer = el("div", "card-drawer");

    // Left: why it ranks here, the score part by part, the commutes both ways
    const left = el("div", "drawer-block");
    left.append(el("h4", "", "Why it ranks here"));
    const why = el("ul", "why-list");
    item.reasons.forEach((r) => why.append(el("li", "", r)));
    item.warnings.forEach((w) => why.append(el("li", "is-warn", w)));
    if (!item.reasons.length && !item.warnings.length) why.append(el("li", "", "Nothing stands out either way."));
    left.append(why);

    left.append(el("h4", "", `Score ${item.score}, part by part`));
    const bars = el("div", "bars-list");
    WEIGHT_META.forEach(([key, label]) => {
      const v = item.components[key];
      const row = el("div", "bar-row");
      const track = el("div", "bar-track");
      const fill = el("div", "bar-fill");
      fill.style.width = `${v !== null && v !== undefined ? v : 0}%`;
      track.append(fill);
      row.append(el("span", "", label), track, el("span", "bar-val", v !== null && v !== undefined ? String(Math.round(v)) : "—"));
      bars.append(row);
    });
    left.append(bars);

    if (item.commute && item.commute.people && item.commute.people.length) {
      left.append(el("h4", "", "Commutes both ways"));
      const tbl = el("table", "commute-table");
      tbl.innerHTML = "<thead><tr><th>Person</th><th>Mode</th><th>Out / back</th><th>Bad day</th><th>A month</th><th>Cap</th></tr></thead>";
      const tb = el("tbody");
      item.commute.people.forEach((pr) => {
        const cfg = peopleCfg.get(String(pr.person_id)) || {};
        const d = (pr.destinations || [])[0] || {};
        const tr = el("tr");
        tr.append(
          el("td", "", cfg.name || pr.person_id),
          el("td", "", pr.best_mode || "—"),
          el("td", "", d.outbound_minutes != null ? `${Math.round(d.outbound_minutes)} / ${Math.round(d.return_minutes)} min` : "—"),
          el("td", pr.bad_day_over_cap && !pr.over_cap ? "is-tight" : "", d.outbound_bad_day_minutes != null && d.return_bad_day_minutes != null ? `${Math.round(d.outbound_bad_day_minutes)} / ${Math.round(d.return_bad_day_minutes)}` : "—"),
          el("td", "", item.commute_hours_by_person[pr.person_id] != null ? `${Math.round(item.commute_hours_by_person[pr.person_id])} h` : "—"),
          el("td", pr.over_cap ? "is-over" : "", pr.max_minutes != null ? (pr.over_cap ? `Over ${pr.max_minutes} min` : `${pr.max_minutes} min`) : "None"),
        );
        tb.append(tr);
      });
      tbl.append(tb);
      left.append(tbl);
      left.append(...rentSplitBlock(item));
    }

    // Right: the stage, the tour and the next step, then where to look next
    const right = el("div", "drawer-block");
    right.append(el("h4", "", "Tour and outreach"));
    const stageRow = el("label", "drawer-stage");
    const stageSel = el("select", "stage-select");
    stageSel.dataset.key = "stage";
    STAGES.forEach(([val, label]) => {
      const opt = el("option", "", label);
      opt.value = val;
      stageSel.append(opt);
    });
    stageSel.value = pipe.stage || "found";
    stageSel.addEventListener("change", async () => {
      try {
        await api("/api/pipeline", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: l.id, stage: stageSel.value }),
        });
        await loadState({ preserveForms: true, keepWeights: true });
      } catch (err) {
        setNotice(err.message, "error");
      }
    });
    stageRow.append(el("span", "", "Stage"), stageSel);
    right.append(stageRow);

    const form = el("form", "drawer-form");
    const row1 = el("div", "drawer-form-row");
    const tourIn = el("input", "input"); tourIn.placeholder = "Tour time, e.g. Sat 2:00 PM"; tourIn.value = pipe.tour_time || ""; tourIn.setAttribute("aria-label", "Tour time");
    const dueIn = el("input", "input"); dueIn.type = "date"; dueIn.value = pipe.follow_up_due || ""; dueIn.setAttribute("aria-label", "Follow up by");
    row1.append(tourIn, dueIn);

    const nextIn = el("input", "input"); nextIn.placeholder = "Next step, e.g. confirm the concession and utilities"; nextIn.value = pipe.next_action || ""; nextIn.setAttribute("aria-label", "Next step");
    const noteIn = el("input", "input"); noteIn.placeholder = "Private note (left out of the CSV and the shared page)"; noteIn.value = ann.note || ""; noteIn.setAttribute("aria-label", "Private note");

    const saveRow = el("div", "weights-foot");
    const st = el("span", "form-status", "");
    const saveBtn = el("button", "btn btn-ink btn-sm", "Save");
    saveBtn.type = "submit";
    saveBtn.dataset.key = "save";
    saveRow.append(st, saveBtn);

    form.append(row1, nextIn, noteIn, saveRow);
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      saveBtn.disabled = true;
      try {
        await api("/api/pipeline", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            id: l.id,
            tour_time: tourIn.value || null,
            follow_up_due: dueIn.value || null,
            next_action: nextIn.value,
            note: noteIn.value,
          }),
        });
        st.textContent = "Saved";
        st.dataset.tone = "success";
        await loadState({ preserveForms: true, keepWeights: true });
      } catch (err) {
        st.textContent = err.message;
        st.dataset.tone = "error";
      } finally {
        saveBtn.disabled = false;
      }
    });
    right.append(form);

    const links = el("div", "drawer-links");
    if (num(l.lat) !== null && num(l.lon) !== null) {
      const mapBtn = el("button", "text-btn", "Show on the map");
      mapBtn.type = "button";
      mapBtn.addEventListener("click", () => {
        selectedMapId = l.id;
        switchTab("map");
      });
      links.append(mapBtn);
    }
    if (l.url) {
      const openA = el("a", "", "Open the listing");
      openA.href = l.url;
      openA.target = "_blank";
      openA.rel = "noopener noreferrer";
      links.append(openA);
    }
    if (links.childNodes.length) right.append(links);
    if (l.amenities && l.amenities.length) right.append(el("p", "drawer-notes-meta", l.amenities.join(" · ")));
    if (l.notes) right.append(el("p", "drawer-notes-meta", l.notes));

    drawer.append(left, right);
    return drawer;
  }

  // Who might pay what: everyone carries the same total of rent plus their own commuting time
  function rentSplitBlock(item) {
    if (residentsCount() < 2) return [];
    const names = personNames();
    const head = el("h4", "", "A fair way to split the rent");
    if (!item.rent_split) {
      if (item.commute_hours_month === null) return [];
      if (hourValue() === null) return [head, el("p", "drawer-notes-meta", "Fill in what an hour of commuting costs you, beside the list, to see a split where the longer commute pays less.")];
      return [head, el("p", "drawer-notes-meta", "This needs a workplace for everyone who shares the rent.")];
    }
    const list = el("table", "commute-table");
    const body = el("tbody");
    Object.entries(item.rent_split).forEach(([id, share]) => {
      const tr = el("tr");
      tr.append(el("td", "", names.get(id) || id), el("td", "", `${fmtMoney(share)}/mo`), el("td", "", `${Math.round(item.commute_hours_by_person[id])} hours of commuting`));
      body.append(tr);
    });
    list.append(body);
    return [head, list, el("p", "drawer-notes-meta", `Counts an hour at ${fmtMoney(hourValue())} and assumes equal bedrooms. A place to start talking, not a ruling.`)];
  }

  // ------------------------------------------------------------------ Map Tab
  function ensureMap() {
    const isDemo = state.listings.length > 0 && state.listings.every((l) => l.synthetic === true);
    if (!mapReady && !isDemo) {
      $("#map-gate").hidden = false;
      $("#map-layout").hidden = true;
      return;
    }
    $("#map-gate").hidden = true;
    $("#map-layout").hidden = false;
    initLeaflet();
    updateMapMarkers();
  }

  function initLeaflet() {
    if (mapReady || !window.L) return;
    const center = state.config.center || [41.8781, -87.6298];
    leafletMap = window.L.map("listing-map", { zoomControl: true, preferCanvas: true }).setView(center, 12);
    if (!(demo && demo.basemap(leafletMap))) {
      window.L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors',
        maxZoom: 19,
      }).addTo(leafletMap);
    }
    leafletMap.createPane("zone").style.zIndex = 350; // over the map, under the homes
    markerLayer = window.L.layerGroup().addTo(leafletMap);
    landmarkLayer = window.L.layerGroup().addTo(leafletMap);
    mapReady = true;
  }

  function updateMapMarkers() {
    if (!mapReady || !leafletMap) return;
    setTimeout(() => leafletMap.invalidateSize(), 40);
    drawZone();
    markerLayer.clearLayers();
    landmarkLayer.clearLayers();

    const scored = computeHomes();
    const mapped = scored.filter((item) => num(item.listing.lat) !== null && num(item.listing.lon) !== null);
    const missing = scored.length - mapped.length;
    $("#locate-listings-btn").hidden = !missing;
    $("#map-status").textContent = `${mapped.length.toLocaleString()} of ${scored.length.toLocaleString()} homes on the map` + (missing ? `. ${missing} gave no address that could be placed.` : ". Pick one to see its rent and everyone’s commute.");

    // the tiers from strongest to weakest: the navy, two lighter steps of it, then an empty ring
    const colors = { contact_now: "#0f2e66", strong_next: "#4a68a0", watch: "#98a3b8", ruled_out: "#ffffff" };
    const passing = mapped.filter((x) => x.passes);
    const bounds = (passing.length > 2 ? passing : mapped).map((x) => [num(x.listing.lat), num(x.listing.lon)]); // open on what passes, not on a stray ad far out
    const sidebar = $("#map-sidebar");
    sidebar.replaceChildren();

    const ordered = selectedMapId ? [...mapped.filter((x) => x.listing.id === selectedMapId), ...mapped.filter((x) => x.listing.id !== selectedMapId)] : mapped;
    // Drawn from the bottom of the ranking up, so a good home is never hidden under a ruled-out one
    [...mapped].reverse().forEach((item) => {
      const l = item.listing;
      const lat = num(l.lat), lon = num(l.lon);
      const selected = selectedMapId === l.id;
      const marker = window.L.circleMarker([lat, lon], {
        radius: selected ? 10 : item.tier === "contact_now" ? 8 : 7,
        color: selected ? "#151b24" : item.tier === "ruled_out" ? "#7f8792" : "#ffffff",
        weight: selected ? 3 : item.tier === "ruled_out" ? 1.5 : 2,
        fillColor: colors[item.tier] || "#0f2e66",
        fillOpacity: 1,
      });
      const esc = (t) => String(t).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
      const popup = `<strong>${item.rank}. ${esc(splitTitle(l.title || l.address)[0])}</strong><br>${fmtMoney(item.cost_per_person)} each · ${fmtMoney(item.effective_monthly_cost)}/mo<br>${TIER_LABEL[item.tier] || item.tier} · score ${item.score}`;
      marker.bindPopup(popup);
      marker.on("click", () => {
        selectedMapId = l.id;
        updateMapMarkers();
      });
      markerLayer.addLayer(marker);
      if (selected) marker.openPopup();
    });

    ordered.slice(0, mapLimit).forEach((item) => {
      const l = item.listing;
      const card = el("button", `map-card${selectedMapId === l.id ? " is-selected" : ""}`);
      card.type = "button";
      const top = el("div", "map-card-top");
      top.append(el("strong", "", `${item.rank}. ${splitTitle(l.title || l.address)[0]}`), el("span", "map-card-price", `${fmtMoney(item.cost_per_person)} each`));
      card.append(top, el("div", "map-card-sub", [splitTitle(l.title || "")[1], `${l.bedrooms ?? "?"} bd · ${l.bathrooms ?? "?"} ba`, TIER_LABEL[item.tier]].filter(Boolean).join(" · ")));
      if (item.commute && item.commute.people) card.append(commuteLines(item));
      card.addEventListener("click", () => {
        selectedMapId = l.id;
        leafletMap.setView([num(l.lat), num(l.lon)], Math.max(leafletMap.getZoom(), 13));
        updateMapMarkers();
        sidebar.scrollTop = 0;
      });
      sidebar.append(card);
    });
    if (ordered.length > mapLimit) {
      const more = el("button", "btn btn-quiet btn-sm map-more", `Show ${Math.min(PAGE, ordered.length - mapLimit)} more`);
      more.type = "button";
      more.addEventListener("click", () => { mapLimit += PAGE; const at = sidebar.scrollTop; updateMapMarkers(); sidebar.scrollTop = at; });
      sidebar.append(more);
    }

    if ($("#map-show-landmarks").checked) {
      (state.config.people || []).forEach((p) => {
        (p.destinations || []).forEach((d) => {
          if (num(d.lat) !== null && num(d.lon) !== null) {
            const m = window.L.circleMarker([num(d.lat), num(d.lon)], {
              radius: 6, color: "#0f2e66", weight: 3, fillColor: "#ffffff", fillOpacity: 1,
            });
            const box = el("span");
            box.append(el("strong", "", p.name || p.id), el("br"), document.createTextNode(d.name || d.id));
            m.bindPopup(box);
            landmarkLayer.addLayer(m);
            bounds.push([num(d.lat), num(d.lon)]);
          }
        });
      });
    }

    if (bounds.length && !selectedMapId && !mapFitted) {
      mapFitted = true;
      leafletMap.fitBounds(bounds, { padding: [36, 36], maxZoom: 13 });
    }
  }

  // ------------------------------------------------------------------ The commute area (GET /api/reach, drawn with reach.js)
  const GRID_SPEED = { walk: 54, bike: 200, drive: 500 }; // metres a minute between two measured points

  // Minutes in every cell for someone whose trips came back as a grid of points instead of transit stops
  function gridField(person, grid) {
    const Reach = window.GoldblumReach;
    const field = new Float32Array(grid.cols * grid.rows).fill(Infinity);
    const radius = (person.spacing_m || 500) * 0.8;
    const lonStep = (grid.east - grid.west) / grid.cols;
    person.stops.forEach(([lat, lon, minutes]) => {
      const col = Math.round((lon - grid.west) / lonStep);
      const reach = Math.ceil(radius / grid.cellM) + 1;
      const row = Math.round(((grid.north - lat) / (grid.north - grid.south)) * grid.rows);
      for (let y = Math.max(0, row - reach - 2); y <= Math.min(grid.rows - 1, row + reach + 2); y += 1) {
        for (let x = Math.max(0, col - reach); x <= Math.min(grid.cols - 1, col + reach); x += 1) {
          const m = Reach.metres(lat, lon, grid.latAt(y), grid.lonAt(x));
          if (m > radius) continue;
          const i = y * grid.cols + x;
          field[i] = Math.min(field[i], minutes + m / GRID_SPEED[person.mode]);
        }
      }
    });
    return field;
  }

  async function loadZone() {
    const note = $("#zone-note");
    note.textContent = "Reading the timetables. The first time takes 10 to 20 seconds.";
    const answer = await api("/api/reach");
    const people = (answer.people || []).map((p) => ({ ...p, work: { lat: p.dest[0], lon: p.dest[1] } }));
    const usable = people.filter((p) => p.stops.length);
    if (!usable.length) throw new Error((people[0] && people[0].error) || "No workplaces yet. Add them under Brief & sources.");
    const grid = window.GoldblumReach.makeGrid(usable, { padKm: 20, maxCells: 800000 });
    const fields = new Map(usable.map((p) => [String(p.id), p.kind === "grid" ? gridField(p, grid) : window.GoldblumReach.minutesField(p, grid)]));
    zone = { people, usable, grid, fields, overlay: null };
  }

  function drawZone() {
    const who = $("#zone-select").value;
    const note = $("#zone-note");
    $("#zone-key").hidden = !who || !zone;
    if (zone && zone.overlay) { zone.overlay.remove(); zone.overlay = null; }
    if (!who) { note.textContent = ""; return; }
    if (!zone || !leafletMap) return;
    const people = who === "all" ? zone.usable : zone.usable.filter((p) => String(p.id) === who);
    if (!people.length) { note.textContent = `${personNames().get(who) || who}: ${(zone.people.find((p) => String(p.id) === who) || {}).error || "no trips found"}`; return; }
    const caps = people.map((p) => capOverrides[p.id] ?? num(p.cap) ?? 45);
    const { grid } = zone;
    const mix = window.GoldblumReach.combine(people.map((p) => zone.fields.get(String(p.id))), caps, grid);
    const canvas = document.createElement("canvas");
    canvas.width = grid.cols;
    canvas.height = grid.rows;
    const image = new ImageData(grid.cols, grid.rows);
    const inside = (i) => mix.longest[i] !== Infinity;
    for (let i = 0; i < mix.longest.length; i += 1) {
      if (!inside(i)) continue;
      const edge = !inside(i - 1) || !inside(i + 1) || !inside(i - grid.cols) || !inside(i + grid.cols);
      image.data.set([29, 74, 158, edge ? 190 : 62], i * 4);
    }
    canvas.getContext("2d").putImageData(image, 0, 0);
    zone.overlay = window.L.imageOverlay(canvas.toDataURL(), [[grid.south, grid.west], [grid.north, grid.east]], { pane: "zone", interactive: false }).addTo(leafletMap);
    const limits = people.map((p, i) => `${p.name} ${caps[i]} min`).join(", ");
    const lost = who === "all" ? zone.people.filter((p) => !p.stops.length).map((p) => p.name) : [];
    const cut = people.filter((p, i) => caps[i] > p.max_minutes).map((p) => `${p.name}’s is drawn to ${p.max_minutes} min`);
    note.textContent = [
      mix.inside ? `Limits: ${limits}. A close estimate: a home at the edge can pass or miss by a few minutes.` : `Nowhere fits ${people.length > 1 ? "everyone" : "this limit"}: ${limits}. Try a longer cap on the Shortlist tab.`,
      lost.length ? `Leaves out ${lost.join(", ")}: no answer from the timetables.` : "",
      cut.length ? `${cut.join(", ")}.` : "",
    ].filter(Boolean).join(" ");
  }

  function renderZoneSelect() {
    const select = $("#zone-select");
    const keep = select.value;
    const people = state.config.people || [];
    $("#zone-field").hidden = !people.length;
    const option = (value, text) => { const o = el("option", "", text); o.value = value; return o; };
    select.replaceChildren(option("", "Off"), ...(people.length > 1 ? [option("all", "Everyone together")] : []), ...people.map((p) => option(String(p.id), p.name || p.id)));
    select.value = [...select.options].some((o) => o.value === keep) ? keep : "";
    const places = JSON.stringify(people.map((p) => [p.id, p.modes, p.max_minutes, (p.destinations || []).map((d) => [d.lat, d.lon, d.days_per_week])]));
    if (zone && zone.places !== places) { if (zone.overlay) zone.overlay.remove(); zone = null; if (select.value) switchZone(); }
    zonePlaces = places;
  }
  let zonePlaces = "";

  async function switchZone() {
    if ($("#zone-select").value && !zone) {
      $("#zone-select").disabled = true;
      try {
        await loadZone();
        zone.places = zonePlaces;
      } catch (err) {
        $("#zone-select").value = "";
        $("#zone-note").textContent = `The commute area could not be drawn: ${err.message}`;
        return;
      } finally { $("#zone-select").disabled = false; }
    }
    drawZone();
  }

  // ------------------------------------------------------------------ Compare Tab
  function renderCompare() {
    const wrap = $("#compare-wrap");
    const scored = computeHomes();
    const byId = new Map(scored.map((s) => [s.listing.id, s]));
    const items = compareIds.map((id) => byId.get(id)).filter(Boolean);
    $("#compare-count").textContent = String(items.length);

    if (!items.length) {
      wrap.innerHTML = '<div class="empty-box"><h3>Nothing to compare yet</h3><p>Tick Compare on up to four apartments in the shortlist, or load the top three.</p></div>';
      return;
    }

    const res = residentsCount();
    const budgetPP = budgetEach();
    const names = personNames();

    // Indexes of the single best value in a row; nothing is marked when values tie or are unknown.
    const best = (values, dir) => {
      const known = values.map((v, i) => [v, i]).filter(([v]) => v !== null && v !== undefined);
      if (known.length < 2) return [];
      const target = dir === "min" ? Math.min(...known.map(([v]) => v)) : Math.max(...known.map(([v]) => v));
      const hits = known.filter(([v]) => v === target).map(([, i]) => i);
      return hits.length === known.length ? [] : hits;
    };
    const lines = (main, sub, cls) => {
      const frag = document.createDocumentFragment();
      const m = el("span", `cell-lines${cls ? ` ${cls}` : ""}`);
      if (main instanceof Node) m.append(main); else m.textContent = main;
      frag.append(m);
      if (sub) frag.append(el("span", "cell-sub", sub));
      return frag;
    };

    const tbl = el("table", "compare-table");
    tbl.style.setProperty("--finalists", String(items.length));
    const cols = el("colgroup");
    cols.append(el("col", "compare-label-col"));
    items.forEach(() => cols.append(el("col")));
    tbl.append(cols);

    const thead = el("thead");
    const hr = el("tr");
    const corner = el("th", "compare-corner", "In rank order");
    hr.append(corner);
    items.forEach((it) => {
      const th = el("th");
      const [name, hood] = splitTitle(it.listing.title || it.listing.address || "Untitled");
      const titleLine = el("span", "compare-col-title");
      titleLine.append(el("span", "compare-col-rank", String(it.rank)), el("span", "compare-col-name", name));
      const meta = el("span", "compare-col-meta", [hood, `score ${it.score}`].filter(Boolean).join(" · "));
      th.append(titleLine, meta, statusWords(it, "compare-col-state"));
      hr.append(th);
    });
    thead.append(hr);
    tbl.append(thead);

    const tbody = el("tbody");
    const addSection = (title, note) => {
      const tr = el("tr", "compare-section-row");
      const td = el("td");
      td.append(el("span", "compare-section-title", title));
      if (note) td.append(el("span", "compare-section-note", note));
      td.colSpan = items.length + 1;
      tr.append(td);
      tbody.append(tr);
    };
    const addRow = (label, render, opts = {}) => {
      const tr = el("tr");
      const th = el("td", "compare-row-label");
      th.append(lines(label, opts.labelSub));
      tr.append(th);
      const winners = opts.best || [];
      items.forEach((it, idx) => {
        const td = el("td");
        const value = render(it, idx);
        if (value instanceof Node) td.append(value); else td.textContent = value;
        // the row's best value: the figure in the heavier weight and the word for why, no colour
        if (winners.includes(idx)) {
          td.classList.add("compare-best");
          const first = td.querySelector(".cell-lines") || td;
          first.append(el("span", "best-tag", (opts.note || "best").toLowerCase()));
        }
        tr.append(td);
      });
      tbody.append(tr);
    };

    addSection("Cost and space", budgetPP !== null ? `Budget ${fmtMoney(budgetPP)} each` : null);
    addRow("Rent each", (i) => {
      const frag = document.createDocumentFragment();
      if (i.cost_per_person === null) return lines("Unknown", null, "cell-quiet");
      const main = el("span", "cell-figure", fmtMoney(i.cost_per_person));
      frag.append(lines(main, `${fmtMoney(i.effective_monthly_cost)}/mo in all, after concessions`));
      frag.append(rentMeter(i.cost_per_person, "is-compact"));
      return frag;
    }, { best: best(items.map((i) => i.cost_per_person), "min"), note: "Lowest", labelSub: "effective, split evenly" });
    if (hourValue() !== null) {
      addRow("With commuting time", (i) => (i.true_monthly_cost === null ? lines("Unknown", null, "cell-quiet") : lines(el("span", "cell-figure", `${fmtMoney(i.true_monthly_cost)}/mo`))),
        { best: best(items.map((i) => i.true_monthly_cost), "min"), note: "Lowest", labelSub: `an hour at ${fmtMoney(hourValue())}` });
    }
    addRow("Concessions and fees", (i) => {
      const parts = [];
      if (i.listing.concession_text) parts.push(i.listing.concession_text);
      if (num(i.listing.monthly_fees)) parts.push(`${fmtMoney(i.listing.monthly_fees)}/mo fees`);
      if (num(i.listing.one_time_fees)) parts.push(`${fmtMoney(i.listing.one_time_fees)} to move in`);
      return lines(parts.join(" · ") || "None stated", null, parts.length ? "" : "cell-quiet");
    });
    addRow("Rooms", (i) => lines(el("span", "cell-figure", `${i.listing.bedrooms ?? "?"} bd · ${i.listing.bathrooms ?? "?"} ba`)), { best: best(items.map((i) => num(i.listing.bathrooms)), "max"), note: "Most baths" });
    addRow("Floor area", (i) => {
      const sq = num(i.listing.sqft);
      return sq ? lines(el("span", "cell-figure", `${Math.round(sq / res).toLocaleString()} sq ft each`), `${Math.round(sq).toLocaleString()} sq ft in all`) : lines("Unknown", "verify on the tour", "cell-quiet");
    }, { best: best(items.map((i) => num(i.listing.sqft)), "max"), note: "Most room" });
    addRow("Move-in, pets, parking", (i) => {
      const p = i.listing.pets === true ? "Pets ok" : i.listing.pets === false ? "No pets" : "Pets unknown";
      const pk = i.listing.parking === true ? "Parking" : i.listing.parking === false ? "No parking" : "Parking unknown";
      const date = i.listing.available_date ? fmtDate(i.listing.available_date) : "Date unknown";
      return lines(`${date.charAt(0).toUpperCase()}${date.slice(1)} · ${p} · ${pk}`);
    });

    if ((state.config.people || []).length) {
      addSection("Commutes", "Longest usual trip against each cap, out and back");
      (state.config.people || []).forEach((person) => {
        const cap = capOverrides[person.id] ?? num(person.max_minutes);
        const legs = items.map((it) => {
          const pr = it.commute && (it.commute.people || []).find((x) => String(x.person_id) === String(person.id));
          return pr && pr.complete ? pr : null;
        });
        addRow(names.get(String(person.id)) || person.id, (it, idx) => {
          const pr = legs[idx];
          if (!pr) return lines("Not computed", null, "cell-quiet");
          const d = (pr.destinations || [])[0] || {};
          const worst = Math.round(num(pr.worst_leg_minutes));
          const band = capBand(num(pr.worst_leg_minutes), cap);
          const frag = document.createDocumentFragment();
          const main = el("span", "commute-cell");
          main.dataset.band = band || "under";
          main.append(el("span", "cell-figure", `${worst} min`), el("span", "commute-cell-mode", ` ${pr.best_mode || ""}`));
          if (band === "over" || band === "tight") main.append(el("span", "band-note", commuteNote(band, worst, cap)));
          frag.append(lines(main));
          frag.append(meter(worst, cap, commuteScaleMax, band, "compare-meter"));
          const sub = [d.outbound_minutes != null ? `${Math.round(d.outbound_minutes)} out, ${Math.round(d.return_minutes)} back` : null, num(pr.bad_day_leg_minutes) !== null && Math.round(pr.bad_day_leg_minutes) > worst ? `${Math.round(pr.bad_day_leg_minutes)} on a bad day` : null].filter(Boolean).join(" · ");
          if (sub) frag.append(el("span", "cell-sub", sub));
          return frag;
        }, { best: best(legs.map((pr) => (pr ? num(pr.worst_leg_minutes) : null)), "min"), note: "Shortest", labelSub: cap != null ? `cap ${cap} min` : "no cap" });
      });
    }

    if (items.some((i) => i.commute_hours_month !== null)) {
      addRow("All together", (i) => (i.commute_hours_month === null ? lines("Not timed", null, "cell-quiet") : lines(el("span", "cell-figure", `${Math.round(i.commute_hours_month)} hours a month`))),
        { best: best(items.map((i) => i.commute_hours_month), "min"), note: "Least" });
    }

    addSection("Decision");
    addRow("Why it ranks here", (i) => {
      const frag = document.createDocumentFragment();
      if (!i.reasons.length) frag.append(el("span", "cell-lines cell-quiet", "—"));
      i.reasons.forEach((r) => frag.append(el("span", "cell-lines", r)));
      return frag;
    });
    addRow("Check on the tour", (i) => {
      const frag = document.createDocumentFragment();
      if (!i.warnings.length) frag.append(el("span", "cell-lines cell-quiet", "Nothing open"));
      i.warnings.forEach((w) => frag.append(el("span", "cell-lines cell-warn", w)));
      return frag;
    });
    tbl.append(tbody);
    wrap.replaceChildren(tbl);
  }

  // ------------------------------------------------------------------ Pipeline Tab
  function renderPipeline() {
    const scored = computeHomes();
    const groups = {
      tours: scored.filter((x) => ["tour_booked", "toured", "applied", "signed"].includes((x.listing.pipeline || {}).stage)),
      active: scored.filter((x) => ["contacted", "replied"].includes((x.listing.pipeline || {}).stage)),
      ready: scored.filter((x) => {
        const stage = (x.listing.pipeline || {}).stage || "found";
        return x.tier !== "ruled_out" && (stage === "verified" || (stage === "found" && x.passes));
      }),
    };

    // the columns carry their own counts; the one number they don't is how many were still live at the last check
    const live = state.listings.filter((l) => (l.pipeline || {}).live_status === "active").length;
    $("#pipeline-sub").textContent = `Replies, booked tours and follow-ups in one place. ${live ? `${live} ${live === 1 ? "listing was" : "listings were"} still live at the last recheck. ` : ""}Goldblum never sends an email or an application for you.`;

    groups.ready.sort((a, b) => Number(Boolean(a.price_flag)) - Number(Boolean(b.price_flag)));

    const board = $("#pipeline-board");
    board.replaceChildren();
    [
      ["Ready to contact", groups.ready],
      ["Contacted and replied", groups.active],
      ["Tours, applications, leases", groups.tours],
    ].forEach(([title, list]) => {
      const col = el("div", "pipe-col");
      const head = el("div", "pipe-col-head");
      head.append(el("span", "", title), el("span", "", String(list.length)));
      col.append(head);
      if (!list.length) col.append(el("p", "sub-copy", "Nothing here yet."));
      list.forEach((it, index) => {
        if (index === 12) col.append(el("p", "sub-copy", `${list.length - 12} more on the Shortlist tab.`));
        if (index >= 12) return;
        const l = it.listing;
        const p = l.pipeline || {};
        const card = el("div", "pipe-card");
        const title = el("div", "pipe-card-title");
        title.append(el("span", "rank", String(it.rank)), document.createTextNode(splitTitle(l.title || l.address)[0]));
        card.append(title, el("div", "pipe-card-meta", `${fmtMoney(it.cost_per_person)} each · ${fmtMoney(it.effective_monthly_cost)}/mo`));
        if (it.price_flag) card.append(el("div", "pipe-card-next is-tight", "Check this price: far below similar homes. See it before you send money."));
        if (p.tour_time) card.append(el("div", "pipe-card-tour", `Tour ${p.tour_time}`));
        if (p.next_action) card.append(el("div", "pipe-card-next", `Next: ${p.next_action}`));
        const sel = el("select", "stage-select");
        sel.setAttribute("aria-label", `Stage for ${splitTitle(l.title || l.address)[0]}`);
        STAGES.forEach(([v, lbl]) => { const o = el("option", "", lbl); o.value = v; sel.append(o); });
        sel.value = p.stage || "found";
        sel.addEventListener("change", async () => {
          await api("/api/pipeline", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id: l.id, stage: sel.value }) });
          await loadState({ preserveForms: true, keepWeights: true });
        });
        card.append(sel);
        col.append(card);
      });
      board.append(col);
    });

    const evList = $("#events-list");
    evList.replaceChildren();
    if (!state.events.length) {
      evList.append(el("li", "", "Nothing yet. Stage changes and live checks show up here."));
    } else {
      const titles = new Map(state.listings.map((l) => [String(l.id), splitTitle(l.title || l.address || l.id)[0]]));
      state.events.slice(0, 15).forEach((ev) => {
        const li = el("li");
        const who = ev.listing_id ? titles.get(String(ev.listing_id)) || ev.listing_id : "";
        const what = el("span", "", `${who ? `${who}: ` : ""}${String(ev.summary || "").replace(/_/g, " ")}`);
        if (ev.listing_id) what.title = String(ev.listing_id);
        li.append(what, el("span", "event-time", (ev.occurred_at || "").slice(0, 16).replace("T", " ")));
        evList.append(li);
      });
    }
  }

  // ------------------------------------------------------------------ Brief, Household & Sources Tab
  function renderBriefForm() {
    const s = state.config.search || {};
    $("#setup-city").value = state.config.city || "";
    $("#setup-residents").value = String(residentsCount());
    $("#setup-currency").value = currencyCode();
    $("#setup-timezone").value = state.config.timezone || "UTC";
    $("#setup-budget").value = num(s.budget_per_person) ?? "";
    $("#setup-max-rent").value = num(s.max_rent) ?? "";
    $("#setup-bedrooms").value = num(s.min_bedrooms) ?? "";
    $("#setup-bathrooms").value = num(s.min_bathrooms) ?? "";
    $("#setup-sqft").value = num(s.min_sqft) ?? "";
    $("#setup-move-in").value = s.move_in_date || "";
    $("#setup-pets").checked = s.pets_required === true;
    $("#setup-parking").checked = s.parking_required === true;
  }

  function renderHouseholdForm() {
    const r = state.config.routing || {};
    const eng = r.engine || "transitous";
    $("#route-engine-select").value = eng;
    $("#motis-url-wrap").hidden = eng !== "motis";
    $("#motis-url-input").value = r.motis_url || "http://127.0.0.1:8080/api/v1/plan";
    $("#route-outbound-input").value = r.outbound_time || "08:00";
    $("#route-return-input").value = r.return_time || "17:30";
    $("#route-date-input").value = r.date || "";
    $("#routing-json").value = JSON.stringify(r, null, 2);
    draftPeople = JSON.parse(JSON.stringify(state.config.people || []));
    renderPeopleEditor();
  }

  function renderPeopleEditor() {
    const list = $("#people-list");
    list.replaceChildren();
    if (!draftPeople.length) {
      list.append(el("p", "sub-copy", "No roommates yet. Add one to set where they commute and their cap."));
      return;
    }
    draftPeople.forEach((p, idx) => {
      const box = el("div", "person-box");
      const top = el("div", "person-top");
      const nameF = el("label", "field"); nameF.append(el("span", "", "Name"));
      const nameIn = document.createElement("input"); nameIn.value = p.name || p.id || "";
      nameIn.addEventListener("input", () => { p.name = nameIn.value; });
      nameF.append(nameIn);

      const capF = el("label", "field"); capF.append(el("span", "", "Max min"));
      const capIn = document.createElement("input"); capIn.type = "number"; capIn.min = "5"; capIn.max = "180"; capIn.value = p.max_minutes ?? "";
      capIn.addEventListener("input", () => { p.max_minutes = num(capIn.value); });
      capF.append(capIn);

      const rmBtn = el("button", "btn btn-quiet btn-sm", "Remove"); rmBtn.type = "button";
      rmBtn.addEventListener("click", () => { draftPeople.splice(idx, 1); renderPeopleEditor(); });
      top.append(nameF, capF, rmBtn);

      const modes = el("div", "mode-row");
      MODES.forEach((m) => {
        const lbl = el("label", "check");
        const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = (p.modes || []).includes(m);
        cb.addEventListener("change", () => {
          const set = new Set(p.modes || []);
          if (cb.checked) set.add(m); else set.delete(m);
          p.modes = [...set];
        });
        lbl.append(cb, el("span", "", m));
        modes.append(lbl);
      });

      box.append(top, modes);

      (p.destinations || []).forEach((d) => {
        const dr = el("div", "dest-row");
        const dn = el("label", "field"); dn.append(el("span", "", "Destination"));
        const dni = document.createElement("input"); dni.value = d.name || d.id || ""; dni.addEventListener("input", () => { d.name = dni.value; });
        dn.append(dni);

        const latF = el("label", "field"); latF.append(el("span", "", "Lat"));
        const latI = document.createElement("input"); latI.type = "number"; latI.step = "any"; latI.value = d.lat ?? ""; latI.addEventListener("input", () => { d.lat = num(latI.value); });
        latF.append(latI);

        const lonF = el("label", "field"); lonF.append(el("span", "", "Lon"));
        const lonI = document.createElement("input"); lonI.type = "number"; lonI.step = "any"; lonI.value = d.lon ?? ""; lonI.addEventListener("input", () => { d.lon = num(lonI.value); });
        lonF.append(lonI);

        const daysF = el("label", "field"); daysF.append(el("span", "", "Days/wk"));
        const daysI = document.createElement("input"); daysI.type = "number"; daysI.min = "0"; daysI.max = "7"; daysI.value = d.days_per_week ?? 5; daysI.addEventListener("input", () => { d.days_per_week = num(daysI.value) ?? 5; });
        daysF.append(daysI);

        const geoBtn = el("button", "btn btn-quiet btn-sm", "Lookup"); geoBtn.type = "button";
        geoBtn.title = "Geocode destination address via US Census / OpenStreetMap Nominatim";
        geoBtn.addEventListener("click", async () => {
          const query = dni.value.trim();
          if (!query) return;
          geoBtn.disabled = true; geoBtn.textContent = "…";
          try {
            const res = await api("/api/geocode", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ address: query }) });
            if (res.matches && res.matches.length) {
              d.lat = Number(res.matches[0].lat.toFixed(5));
              d.lon = Number(res.matches[0].lon.toFixed(5));
              latI.value = String(d.lat); lonI.value = String(d.lon);
              d.matched_address = res.matches[0].address;
              setNotice(`Located via ${res.provider}: ${res.matches[0].address}`);
            } else {
              setNotice("No address match found. Try adding city/country.", "warning");
            }
          } catch (err) {
            setNotice(err.message, "error");
          } finally {
            geoBtn.disabled = false; geoBtn.textContent = "Lookup";
          }
        });

        dr.append(dn, latF, lonF, daysF, geoBtn);
        box.append(dr);
        if (d.matched_address) box.append(el("p", "matched-note", `Matched to ${d.matched_address}`));
      });
      list.append(box);
    });
  }

  function renderSourcesPanel() {
    const list = $("#source-run-list");
    list.replaceChildren();
    const sources = state.config.sources || [];
    const runs = state.status.runs || [];
    const latest = new Map();
    runs.forEach((r) => { if (r.source && !latest.has(r.source)) latest.set(r.source, r); });

    if (!sources.length) {
      list.append(el("div", "source-item", "No sources yet. Saving a brief for a city adds the ones Goldblum knows, or add your own below."));
    } else {
      sources.forEach((s) => {
        const run = latest.get(s.id);
        const row = el("div", "source-item");
        const left = el("span");
        const dot = el("span", "source-dot");
        dot.dataset.status = run && s.enabled ? run.status : "ready";
        left.append(dot, el("strong", "", s.name || s.id), document.createTextNode(` (${s.adapter})`));
        const right = el("span", "source-state");
        right.append(el("span", "muted-note", !s.enabled ? "Off" : run ? `${run.status} · ${run.count} listings` : "Ready"));
        if (s.adapter !== "assisted") { // those are read in the user's own browser, so there is nothing to switch
          const flip = el("button", "text-btn", s.enabled ? "Turn off" : "Turn on");
          flip.type = "button";
          flip.setAttribute("aria-label", `${flip.textContent} ${s.name || s.id}`);
          flip.addEventListener("click", async () => {
            flip.disabled = true;
            try {
              await post("/api/sources/switch", { id: s.id, enabled: !s.enabled });
              await loadState({ preserveForms: true, keepWeights: true });
            } catch (err) { flip.disabled = false; setNotice(err.message, "error"); }
          });
          right.append(flip);
        }
        row.append(left, right);
        list.append(row);
      });
    }

    const assisted = $("#assisted-plan");
    assisted.replaceChildren();
    const items = (state.collectionPlan.sources || []).filter((x) => x.action !== "none" && x.action !== "collect_http");
    if (!items.length) assisted.append(el("li", "", "No pending browser-assisted sources."));
    items.forEach((it) => {
      const li = el("li");
      li.textContent = `${it.source.name || it.source.id}: ${it.reason.replace(/_/g, " ")}`;
      assisted.append(li);
    });
  }

  // ------------------------------------------------------------------ First search: one form, then live progress
  let runActive = false;
  let startSkipped = false;
  const TRAVEL = [["transit", "Bus or train"], ["bike", "Bike"], ["transit or bike", "Bus, train or bike"], ["walk", "Walk"], ["drive", "Drive"]];

  function addStartPerson(person = {}) {
    const row = el("div", "start-person");
    const field = (label, cls, attrs, value) => {
      const wrap = el("label", `field ${cls}`);
      const input = document.createElement("input");
      Object.assign(input, attrs);
      input.value = value ?? "";
      wrap.append(el("span", "", label), input);
      row.append(wrap);
    };
    field("Name", "p-name", { placeholder: "Alex", maxLength: 40, autocomplete: "off" }, person.name);
    field("Workplace or school", "p-place", { placeholder: "500 W 2nd St, or a name such as City College", autocomplete: "off" }, person.place);
    field("Longest trip, min", "p-min", { type: "number", min: "5", max: "180", inputMode: "numeric", placeholder: "35" }, person.minutes);
    const wrap = el("label", "field p-how");
    const select = document.createElement("select");
    TRAVEL.forEach(([value, label]) => { const o = el("option", "", label); o.value = value; select.append(o); });
    select.value = person.how || "transit";
    wrap.append(el("span", "", "Gets there by"), select);
    const drop = el("button", "text-btn p-drop", "Remove");
    drop.type = "button";
    drop.addEventListener("click", () => { row.remove(); if (!$("#start-people").children.length) addStartPerson(); });
    row.append(wrap, drop);
    $("#start-people").append(row);
  }

  function openStart() {
    const search = state.config.search || {};
    const people = state.config.people || [];
    if (!$("#start-people").children.length || people.length) {
      $("#start-city").value = state.config.city || $("#start-city").value;
      [["#start-beds", search.min_bedrooms], ["#start-baths", search.min_bathrooms], ["#start-budget", search.budget_per_person]].forEach(([id, v]) => { if (num(v) !== null) $(id).value = v; });
      if (search.move_in_date) $("#start-move-in").value = search.move_in_date;
      $("#start-people").replaceChildren();
      const rows = people.map((p) => {
        const modes = p.modes || [];
        const how = modes.includes("transit") ? (modes.includes("bike") ? "transit or bike" : "transit") : ["bike", "drive", "walk"].find((m) => modes.includes(m));
        return { name: p.name || p.id, place: ((p.destinations || [])[0] || {}).name, minutes: p.max_minutes, how };
      });
      const count = Math.max(1, people.length ? num(search.residents) || 0 : 0, rows.length);
      while (rows.length < count) rows.push({});
      rows.forEach(addStartPerson);
    }
    $("#start-skip-text").textContent = state.listings.length ? "Nothing to change?" : "Already have listings, or want to set each source by hand?";
    $("#start-skip").textContent = state.listings.length ? "Back to the shortlist" : "Open the full setup";
    document.body.classList.add("is-starting");
    $("#start").hidden = false;
    window.scrollTo(0, 0);
  }

  function closeStart() {
    document.body.classList.remove("is-starting");
    $("#start").hidden = true;
  }

  async function submitStart(e) {
    e.preventDefault();
    const st = $("#start-status");
    const rows = [...$("#start-people").children].map((row) => {
      const value = (cls) => row.querySelector(`.${cls} input, .${cls} select`).value.trim();
      return { name: value("p-name").replace(/[:,]/g, " ").trim(), place: value("p-place").replace(/[,\s]+$/, ""), minutes: num(value("p-min")), how: value("p-how") };
    });
    rows.forEach((p, i) => { p.name = p.name || `Person ${i + 1}`; });
    if (new Set(rows.map((p) => p.name.toLowerCase())).size < rows.length) {
      st.textContent = "Two people have the same name. Tell them apart, for example Sam and Sam B.";
      st.dataset.tone = "error";
      return;
    }
    const ask = {
      city: $("#start-city").value.trim(),
      beds: num($("#start-beds").value),
      baths: num($("#start-baths").value),
      budget: num($("#start-budget").value),
      move_in: $("#start-move-in").value,
      people: rows.length,
      work: rows.filter((p) => p.place).map((p) => `${p.name}: ${p.place}${p.minutes ? `, ${Math.round(p.minutes)} min` : ""}, ${p.how}`),
    };
    st.textContent = "";
    // Someone taken off the form is taken out of the search too; find only ever adds.
    const names = new Set(rows.filter((p) => p.place).map((p) => p.name.toLowerCase()));
    const kept = (state.config.people || []).filter((p) => names.has(String(p.name || p.id).toLowerCase()));
    try {
      if (kept.length < (state.config.people || []).length) await post("/api/config", { ...state.config, people: kept });
      await startRun(ask);
    } catch (err) { st.textContent = err.message; st.dataset.tone = "error"; }
  }

  async function startRun(ask) {
    setNotice("");
    try {
      const status = await post("/api/find", ask);
      closeStart();
      watchRun(status, !state.listings.length);
      window.scrollTo(0, 0);
    } catch (err) {
      if ($("#start").hidden) setNotice(err.message, "error"); else throw err;
    }
  }

  const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

  function watchRun(status, first) {
    runActive = true;
    document.body.classList.toggle("is-first-run", first);
    $("#run").hidden = false;
    $("#run-steps").open = first;
    $("#run-stop").hidden = false;
    $("#run-change").hidden = true;
    $("#run-stop").disabled = false;
    $("#run-stop").textContent = "Stop";
    $("#run-close").hidden = true;
    $("#top-refresh-btn").disabled = true;
    renderRun(status);
    const poll = async () => {
      try { status = await api("/api/find/status"); } catch (_) { setTimeout(poll, 3000); return; } // the program may be busy or restarting
      renderRun(status);
      if (status.running) setTimeout(poll, 1000);
      else await endRun(status, first);
    };
    setTimeout(poll, 700);
  }

  async function endRun(status, first) {
    runActive = false;
    document.body.classList.remove("is-first-run");
    $("#run-stop").hidden = true;
    $("#run-change").hidden = Boolean(status.error && !state.listings.length);
    $("#run-close").hidden = false;
    $("#top-refresh-btn").disabled = false;
    await loadState({ keepWeights: !first });
    if (status.error && !state.listings.length) openStart();
    else if (first) switchTab("shortlist");
    $("#run-steps").open = Boolean(status.error);
  }

  function renderRun(status) {
    const now = status.stages.find((x) => x.id === status.stage);
    const result = status.result;
    const title = $("#run-title");
    const line = $("#run-line");
    line.classList.toggle("is-warn", Boolean(status.error));
    if (status.running) {
      const seconds = Math.max(0, (Date.now() - Date.parse(status.started_at)) / 1000);
      title.textContent = state.listings.length ? "Looking for new homes" : "Finding your homes";
      $("#run-time").textContent = clock(seconds);
      line.textContent = `${now ? `${now.label}. ${now.message}` : "Starting"}`;
    } else {
      title.textContent = /^Stopped/.test(status.error || "") ? "Search stopped" : status.error ? "The search did not finish" : "Search finished";
      $("#run-time").textContent = "";
      line.textContent = status.error || (result ? `${result.counts.homes.toLocaleString()} homes, ${result.counts.new.toLocaleString()} of them new. ${result.counts.passing.toLocaleString()} pass every limit.${result.counts.untimed ? ` ${result.counts.untimed.toLocaleString()} more ${result.counts.untimed === 1 ? "has" : "have"} no commute time yet.` : ""}` : "");
    }
    $("#run-hint").hidden = !status.running;

    const stages = $("#run-stages");
    stages.replaceChildren(...status.stages.map((stage) => {
      const li = el("li", "run-stage");
      li.dataset.status = stage.status;
      const word = { waiting: "", running: "now", done: "done", skipped: "skipped", warning: stage.id === status.stage ? "now" : "done, with a note" }[stage.status] ?? stage.status;
      li.append(el("span", "run-stage-name", stage.label), el("span", "run-stage-note", stage.status === "waiting" ? "" : stage.message || ""), el("span", "run-stage-state", word));
      [...stage.warnings, ...stage.notes].slice(0, 6).forEach((text, i) => li.append(el("p", i < stage.warnings.length ? "run-warn" : "run-note", text)));
      return li;
    }));

    const places = $("#run-places");
    const matched = status.workplaces || [];
    const lost = (status.stages.find((x) => x.id === "workplaces") || { warnings: [] }).warnings;
    places.hidden = !matched.length && !lost.length;
    $("#run-places-list").replaceChildren(...lost.map((text) => el("li", "run-warn", text)), ...matched.map((w) => {
      const li = el("li");
      const how = (w.modes || []).filter((m) => m !== "walk" || w.modes.length === 1).join(" or ");
      li.append(el("b", "", w.name), document.createTextNode(` ${w.matched || w.place || "not found"}${w.cap ? `, up to ${w.cap} min` : ""}${how ? ` by ${how}` : ""}`));
      return li;
    }));
    $("#run-places-note").textContent = `Is one of these ${lost.length ? "missing or " : ""}the wrong place? Press ${status.running ? "Stop" : "Change the search"} and give a fuller address.`;
  }

  // ------------------------------------------------------------------ Event Bindings
  function bindEvents() {
    $$(".tab-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
    $$("[data-tab-link]").forEach((b) => b.addEventListener("click", (e) => { e.preventDefault(); switchTab(b.dataset.tabLink); }));

    $$("[data-scope]").forEach((b) => b.addEventListener("click", () => {
      setScope(b.dataset.scope);
      rowLimit = PAGE;
      renderShortlist();
    }));

    $$("#preset-bar .choice").forEach((b) => b.addEventListener("click", () => {
      const preset = b.dataset.preset;
      if (state.weightPresets[preset]) {
        activePreset = preset;
        liveWeights = { ...state.weightPresets[preset] };
        $$("#preset-bar .choice").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
        renderWeightsDrawer();
        renderShortlist();
      }
    }));

    $("#toggle-weights-btn").addEventListener("click", () => {
      const d = $("#weights-drawer");
      d.hidden = !d.hidden;
      $("#toggle-weights-btn").setAttribute("aria-expanded", String(!d.hidden));
    });

    $("#save-weights-btn").addEventListener("click", async () => {
      try {
        await api("/api/weights", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ weights: liveWeights }) });
        setNotice("Ranking weights saved to workspace.");
      } catch (err) { setNotice(err.message, "error"); }
    });

    $("#reset-caps-btn").addEventListener("click", () => {
      capOverrides = {};
      renderCapsStrip();
      renderShortlist();
      renderCompare();
      if (mapReady) updateMapMarkers();
    });

    ["#search-input", "#source-select", "#sort-select", "#unknown-input", "#hide-rejected-input"].forEach((s) => {
      $(s).addEventListener("input", () => { rowLimit = PAGE; renderShortlist(); });
    });
    $("#more-btn").addEventListener("click", () => {
      const next = visibleIds[rowLimit];
      rowLimit += PAGE;
      renderShortlist();
      const first = next && document.querySelector(`[data-listing="${CSS.escape(next)}"] [data-key="details"]`);
      if (first) first.focus({ preventScroll: true });
    });
    $("#hour-input").addEventListener("input", () => {
      const v = num($("#hour-input").value);
      state.config.search = { ...state.config.search, value_of_time_per_hour: v !== null && v >= 0 ? v : null };
      renderHourValue();
      rerank();
    });
    $("#hour-input").addEventListener("change", async () => {
      try { await post("/api/config", state.config); } catch (err) { setNotice(err.message, "error"); }
    });

    $("#show-all-btn").addEventListener("click", () => {
      setScope("all");
      renderShortlist();
    });

    $("#load-map-btn").addEventListener("click", () => {
      $("#map-gate").hidden = true;
      $("#map-layout").hidden = false;
      initLeaflet();
      updateMapMarkers();
    });
    $("#map-show-landmarks").addEventListener("change", updateMapMarkers);
    $("#zone-select").addEventListener("change", switchZone);
    $("#locate-listings-btn").addEventListener("click", async () => {
      const btn = $("#locate-listings-btn");
      btn.disabled = true; btn.textContent = "Locating…";
      try {
        const res = await api("/api/geocode-listings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ limit: 25 }) });
        setNotice(`Geocoded ${res.listings_updated} listing(s) via ${res.provider}.`);
        await loadState({ preserveForms: true, keepWeights: true });
      } catch (err) { setNotice(err.message, "error"); }
      finally { btn.disabled = false; btn.textContent = "Locate missing addresses"; }
    });

    $("#compare-top3-btn").addEventListener("click", () => {
      compareIds = computeHomes().filter((x) => !x.price_flag).slice(0, 3).map((x) => x.listing.id);
      renderShortlist();
      renderCompare();
    });
    $("#compare-clear-btn").addEventListener("click", () => {
      compareIds = [];
      renderShortlist();
      renderCompare();
    });

    $("#recheck-btn").addEventListener("click", async () => {
      const btn = $("#recheck-btn");
      btn.disabled = true; btn.textContent = "Rechecking…";
      try {
        const res = await api("/api/recheck", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ limit: 20 }) });
        setNotice(res.message);
        await loadState({ preserveForms: true, keepWeights: true });
      } catch (err) { setNotice(err.message, "error"); }
      finally { btn.disabled = false; btn.textContent = "Recheck live URLs"; }
    });

    const refresh = () => {
      if (demo || (state.listings.length && state.listings.every((l) => l.synthetic === true))) {
        setNotice(demo ? demo.message : "These are the demo’s invented homes, so there is nothing to refresh. For your own search, run: goldblum --workspace my-search start", "warning");
        window.scrollTo(0, 0);
      } else if (!state.config.city) openStart();
      else startRun({});
    };
    $("#top-refresh-btn").addEventListener("click", refresh);
    $("#run-collect-btn").addEventListener("click", refresh);

    $("#start-add").addEventListener("click", () => { addStartPerson(); $("#start-people").lastElementChild.querySelector("input").focus(); });
    $("#start-skip").addEventListener("click", () => { startSkipped = true; closeStart(); switchTab(state.listings.length ? "shortlist" : "brief"); });
    $("#edit-search-btn").addEventListener("click", openStart);
    $("#run-change").addEventListener("click", () => { $("#run").hidden = true; openStart(); });
    $("#start-form").addEventListener("submit", submitStart);
    $("#run-stop").addEventListener("click", async () => {
      $("#run-stop").disabled = true;
      $("#run-stop").textContent = "Stopping…";
      try { await post("/api/find/stop", {}); } catch (err) { setNotice(err.message, "error"); }
    });
    $("#run-close").addEventListener("click", () => { $("#run").hidden = true; });

    $("#setup-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const st = $("#setup-status");
      const residents = num($("#setup-residents").value) || 1;
      const budget = num($("#setup-budget").value);
      const maxRent = num($("#setup-max-rent").value) ?? (budget !== null ? residents * budget : null);
      try {
        const res = await api("/api/setup", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            city: $("#setup-city").value.trim(),
            timezone: $("#setup-timezone").value.trim() || null,
            currency: $("#setup-currency").value.trim() || null,
            include_sources: true,
            search: {
              residents,
              budget_per_person: budget,
              max_rent: maxRent,
              min_bedrooms: num($("#setup-bedrooms").value),
              min_bathrooms: num($("#setup-bathrooms").value),
              min_sqft: num($("#setup-sqft").value),
              move_in_date: $("#setup-move-in").value || null,
              pets_required: $("#setup-pets").checked,
              parking_required: $("#setup-parking").checked,
            },
          }),
        });
        st.textContent = `Saved (${res.config.timezone}, ${res.config.currency}). Press Refresh to look for homes with it.`;
        st.dataset.tone = "success";
        await loadState({ keepWeights: true });
      } catch (err) { st.textContent = err.message; st.dataset.tone = "error"; }
    });

    $("#route-engine-select").addEventListener("change", () => {
      $("#motis-url-wrap").hidden = $("#route-engine-select").value !== "motis";
    });

    $("#add-person-btn").addEventListener("click", () => {
      const idx = draftPeople.length + 1;
      draftPeople.push({
        id: `person-${idx}`,
        name: `Roommate ${idx}`,
        modes: ["walk", "transit"],
        max_minutes: 35,
        destinations: [{ id: "work", name: "", lat: null, lon: null, days_per_week: 5 }],
      });
      renderPeopleEditor();
    });

    $("#config-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const st = $("#config-status");
      try {
        let routing = JSON.parse($("#routing-json").value || "{}");
        routing.engine = $("#route-engine-select").value;
        routing.outbound_time = $("#route-outbound-input").value || "08:00";
        routing.return_time = $("#route-return-input").value || "17:30";
        if ($("#route-date-input").value) routing.date = $("#route-date-input").value;
        if (routing.engine === "motis") routing.motis_url = $("#motis-url-input").value.trim();
        const cfg = { ...state.config, routing, people: draftPeople };
        await api("/api/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(cfg) });
        st.textContent = "Household & routing saved.";
        st.dataset.tone = "success";
        await loadState({ keepWeights: true });
      } catch (err) { st.textContent = err.message; st.dataset.tone = "error"; }
    });

    $("#route-btn").addEventListener("click", async () => {
      const btn = $("#route-btn");
      btn.disabled = true; btn.textContent = "Routing…";
      setNotice("Computing multi-person commutes…");
      try {
        const res = await api("/api/routes", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        setNotice(`Computed ${res.summary.available_roundtrips} round-trip commute(s) via ${res.engine.name}.`);
        await loadState({ keepWeights: true });
      } catch (err) { setNotice(err.message, "error"); }
      finally { btn.disabled = false; btn.textContent = "Compute routes"; }
    });

    $("#add-source-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const st = $("#add-source-status");
      try {
        await api("/api/sources/add", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            id: $("#src-id").value.trim(),
            name: $("#src-name").value.trim() || $("#src-id").value.trim(),
            adapter: $("#src-adapter").value,
            url: $("#src-url").value.trim(),
            enabled: $("#src-adapter").value !== "assisted",
          }),
        });
        st.textContent = "Source added.";
        st.dataset.tone = "success";
        $("#add-source-form").reset();
        await loadState({ preserveForms: true, keepWeights: true });
      } catch (err) { st.textContent = err.message; st.dataset.tone = "error"; }
    });

    $("#json-file-input").addEventListener("change", async (e) => {
      const file = e.target.files && e.target.files[0];
      if (file) $("#import-json").value = await file.text();
    });
    $("#import-btn").addEventListener("click", async () => {
      const st = $("#import-status");
      try {
        const parsed = JSON.parse($("#import-json").value);
        const endpoint = !Array.isArray(parsed) && parsed.pages_visited ? "/api/assisted-import" : "/api/import";
        const body = endpoint === "/api/import" ? (Array.isArray(parsed) ? { listings: parsed } : parsed) : parsed;
        const res = await api(endpoint, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
        st.textContent = `Imported (${res.observations_added ?? res.imported?.observations_added ?? 0} new observations).`;
        st.dataset.tone = "success";
        await loadState({ preserveForms: true, keepWeights: true });
      } catch (err) { st.textContent = err.message; st.dataset.tone = "error"; }
    });
  }

  bindEvents();
  const phone = matchMedia("(max-width: 760px)");
  const fitSide = () => { $("#side").open = !phone.matches; };
  fitSide();
  phone.addEventListener("change", fitSide);
  $("#side").addEventListener("toggle", () => { if (!phone.matches) $("#side").open = true; });
  const initialTab = location.hash.slice(1);
  if (["map", "compare", "pipeline", "brief"].includes(initialTab)) {
    // a deep link lands on its tab without the tab bar animating from Shortlist
    document.documentElement.classList.add("is-booting");
    switchTab(initialTab);
    requestAnimationFrame(() => requestAnimationFrame(() => document.documentElement.classList.remove("is-booting")));
  }
  loadState().then(async () => {
    if (demo) return;
    try {
      const status = await api("/api/find/status");
      if (status.running) { closeStart(); watchRun(status, !state.listings.length); }
    } catch (_) { /* the shortlist works without it */ }
  });
})();
