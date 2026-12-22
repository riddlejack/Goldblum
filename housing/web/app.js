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
  let draftPeople = [];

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
        maximumFractionDigits: Number.isInteger(n) ? 0 : 0,
      }).format(n);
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
    if (band === "over") return `${Math.round(worst - cap)} min over`;
    if (band === "tight") {
      const spare = Math.round(cap - worst);
      return spare <= 0 ? "at the cap" : `${spare} min spare`;
    }
    return mode || "";
  }

  // One line per roommate: their worst leg as a bar on a shared scale in the colour of its band, their cap a tick.
  function commuteLines(item) {
    const col = el("div", "commute-col");
    const names = personNames();
    (item.commute && item.commute.people ? item.commute.people : []).forEach((pr) => {
      const name = names.get(String(pr.person_id)) || pr.person_id;
      const worst = num(pr.worst_leg_minutes);
      const cap = num(pr.max_minutes);
      const miss = !pr.complete || worst === null;
      const band = miss ? null : capBand(worst, cap);
      const line = el("div", `commute-line${miss ? " is-miss" : ""}`);
      if (band) line.dataset.band = band;
      line.title = miss
        ? `${name}: commute not computed`
        : `${name}: ${Math.round(worst)} min worst leg by ${pr.best_mode || "best mode"}${cap !== null ? `, cap ${cap} min` : ""}`;
      line.append(
        el("span", "commute-name", name),
        meter(miss ? null : worst, cap, commuteScaleMax, band, "commute-meter"),
        el("span", "commute-min", miss ? "—" : `${Math.round(worst)} min`),
        el("span", "commute-note", miss ? "not computed" : commuteNote(band, worst, cap, pr.best_mode)),
      );
      col.append(line);
    });
    return col;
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
    return Math.max(60, Math.ceil(worstSeen / 10) * 10);
  }

  function setNotice(msg, tone) {
    const box = $("#notice");
    box.textContent = msg || "";
    box.hidden = !msg;
    if (tone) box.dataset.tone = tone;
    else delete box.dataset.tone;
  }

  async function api(path, options) {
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

  // ------------------------------------------------------------------ Client-side live scoring (supports instant weight & cap what-if sliders!)
  function effectiveRent(row) {
    const pre = num(row.effective_monthly_cost);
    if (pre !== null) return pre;
    let base = num(row.total_monthly_cost);
    if (base === null) {
      const r = num(row.rent);
      if (r === null) return null;
      base = r + (num(row.monthly_fees) || 0);
    }
    const conc = num(row.concession_months);
    if (conc && conc > 0) {
      const lease = num(row.lease_months) && num(row.lease_months) > conc ? num(row.lease_months) : 12;
      base = (base * (lease - conc)) / lease;
    }
    return Math.round(base * 100) / 100;
  }

  function commuteForListing(listingId) {
    const raw = state.rankings.find((r) => String(r.listing_id) === String(listingId));
    if (!raw) return null;
    const people = (raw.people || []).map((p) => {
      const cap = capOverrides[p.person_id] !== undefined ? capOverrides[p.person_id] : num(p.max_minutes);
      const worst = num(p.worst_leg_minutes);
      const over = Boolean(p.complete && cap !== null && worst !== null && worst > cap);
      return { ...p, max_minutes: cap, over_cap: over };
    });
    const overPeople = people.filter((p) => p.over_cap).map((p) => p.person_id);
    return { ...raw, people, over_cap_people: overPeople, over_cap_count: overPeople.length };
  }

  function clamp(v, lo = 0, hi = 100) { return Math.max(lo, Math.min(hi, v)); }
  function desc(v, best, worst) { return worst <= best ? (v <= best ? 100 : 0) : clamp(((worst - v) / (worst - best)) * 100); }
  function asc(v, worst, best) { return best <= worst ? (v >= best ? 100 : 0) : clamp(((v - worst) / (best - worst)) * 100); }

  function computeClientScores() {
    const serverById = new Map(state.scored.map((s) => [String(s.listing_id), s]));
    const search = state.config.search || {};
    const peopleCfg = state.config.people || [];
    const res = residentsCount();
    const budgetPP = num(search.budget_per_person) ?? (num(search.max_rent) !== null ? num(search.max_rent) / res : null);
    const totalW = Object.values(liveWeights).reduce((a, b) => a + b, 0);

    const out = state.listings.map((row) => {
      const base = serverById.get(String(row.id)) || {};
      const commute = commuteForListing(row.id);
      const eff = effectiveRent(row);
      const cpp = eff !== null ? Math.round((eff / res) * 100) / 100 : null;

      // Re-evaluate excluded list with live cap overrides
      const excluded = (base.excluded || []).filter((f) => f !== "commute");
      if (commute && commute.complete && commute.over_cap_count > 0) excluded.push("commute");
      const eligible = excluded.length === 0;

      // Components
      let rentScore = null;
      if (cpp !== null) {
        rentScore = budgetPP && budgetPP > 0 ? Math.round(desc(cpp, budgetPP * 0.72, budgetPP * 1.35)) : Math.round(desc(cpp, 800, 2400));
      }
      let commuteScore = null;
      if (commute && commute.complete) {
        const oneWays = commute.people.map((p) => (num(p.daily_minutes) ? num(p.daily_minutes) / 2 : num(p.worst_leg_minutes))).filter((x) => x !== null);
        const worsts = commute.people.map((p) => num(p.worst_leg_minutes)).filter((x) => x !== null);
        const caps = commute.people.map((p) => num(p.max_minutes)).filter((x) => x !== null);
        if (oneWays.length) {
          const avg = oneWays.reduce((a, b) => a + b, 0) / oneWays.length;
          const worst = Math.max(...worsts);
          const spread = oneWays.length > 1 ? Math.max(...oneWays) - Math.min(...oneWays) : 0;
          const cap = Math.max(15, caps.length ? Math.min(...caps) : 40);
          let rawC = desc(avg, cap * 0.25, cap * 1.65) * 0.5 + desc(worst, cap * 0.35, cap * 1.75) * 0.35 + desc(spread, 0, Math.max(24, cap * 0.75)) * 0.15;
          if (commute.over_cap_count > 0) rawC = Math.max(0, rawC - 20 * commute.over_cap_count);
          commuteScore = Math.round(clamp(rawC));
        }
      }
      const components = {
        rent: rentScore,
        commute: commuteScore,
        bathrooms: base.components ? base.components.bathrooms : null,
        space: base.components ? base.components.space : null,
        evidence: base.components ? base.components.evidence : 65,
      };
      const knownW = Object.keys(liveWeights).reduce((acc, k) => (components[k] !== null && components[k] !== undefined ? acc + liveWeights[k] : acc), 0);
      const knownAvg = knownW > 0 ? Object.keys(liveWeights).reduce((acc, k) => (components[k] !== null && components[k] !== undefined ? acc + components[k] * liveWeights[k] : acc), 0) / knownW : 0;
      const coverage = totalW > 0 ? knownW / totalW : 1;
      let score = knownAvg * coverage + 45 * (1 - coverage);
      if (!eligible) score = Math.max(0, score - 22 * excluded.length);
      if ((row.pipeline || {}).live_status === "unavailable") score = Math.max(0, score - 40);
      score = Math.round(clamp(score));

      // Live reasons & warnings
      const reasons = [];
      const warnings = [];
      const amenities = row.amenities || [];
      if (amenities.includes("Room in a shared home")) warnings.push("One room, not the whole home");
      if (amenities.includes("Waiting list")) warnings.push("Waiting list, not open now");
      if (amenities.includes("Income-restricted")) warnings.push("Income limits: only for renters who qualify");
      const flags = [...warnings]; // warnings a row doesn't already draw (its bars draw budget and caps, its facts the unknowns)
      if (row.concession_months && eff !== null && num(row.rent)) {
        const months = num(row.concession_months);
        reasons.push(`${fmtMoney(cpp)} each after ${months} ${months === 1 ? "month" : "months"} free`);
      } else if (cpp !== null && budgetPP !== null) {
        const diff = budgetPP - cpp;
        if (diff >= 50) reasons.push(`${fmtMoney(diff)} each under budget`);
        else if (diff < 0) warnings.push(`${fmtMoney(-diff)} each over budget`);
      }
      if (commute && commute.complete) {
        const worst = Math.max(...commute.people.map((p) => num(p.worst_leg_minutes) || 0));
        if (commute.over_cap_count === 0) {
          reasons.push(peopleCfg.length > 1 ? `All ${peopleCfg.length} under their caps, worst ${Math.round(worst)} min` : `Under the cap at ${Math.round(worst)} min`);
        } else {
          const names = new Map(peopleCfg.map((p) => [String(p.id), p.name || p.id]));
          const over = commute.over_cap_people.map((id) => names.get(String(id)) || id).join(", ");
          warnings.push(`Over the cap for ${over}, worst ${Math.round(worst)} min`);
        }
      }
      if (num(row.bathrooms) !== null && res >= 2 && num(row.bathrooms) >= res) {
        reasons.push(`${row.bathrooms} baths for ${res} people`);
      } else if (excluded.includes("bathrooms")) {
        warnings.push(`Only ${row.bathrooms} baths, brief asks ${search.min_bathrooms}`);
        flags.push(warnings[warnings.length - 1]);
      }
      if (num(row.sqft) !== null && num(row.sqft) / res >= 420) {
        reasons.push(`${Math.round(num(row.sqft) / res)} sq ft each`);
      }
      if ((row.pipeline || {}).live_status === "unavailable") { warnings.push("Flagged unavailable"); flags.push("Flagged unavailable"); }
      const needs = base.needs_check || [];
      if (needs.length) warnings.push(`Verify the ${needs.map((f) => FIELD_LABEL[f] || f.replace(/_/g, " ")).join(", ")}`);

      const pipe = row.pipeline || {};
      const explicitTier = pipe.tier || "auto";
      let suggestedTier;
      if (pipe.stage === "dropped" || (row.annotation || {}).status === "rejected" || pipe.live_status === "unavailable") suggestedTier = "ruled_out";
      else if (!eligible) suggestedTier = score >= 42 ? "watch" : "ruled_out";
      else if (score >= 76 && (!commute || commute.over_cap_count === 0)) suggestedTier = "contact_now";
      else if (score >= 62) suggestedTier = "strong_next";
      else suggestedTier = "watch";

      const tier = explicitTier === "auto" ? suggestedTier : explicitTier;
      return {
        listing: row,
        commute,
        score,
        coverage: Math.round(coverage * 100),
        tier,
        eligible,
        excluded,
        needs_check: needs,
        effective_monthly_cost: eff,
        cost_per_person: cpp,
        components,
        reasons: reasons.slice(0, 3),
        warnings: warnings.slice(0, 3),
        flags,
      };
    });

    const tierOrder = { contact_now: 0, strong_next: 1, watch: 2, ruled_out: 3 };
    out.sort((a, b) =>
      (tierOrder[a.tier] ?? 2) - (tierOrder[b.tier] ?? 2) ||
      (a.eligible === b.eligible ? 0 : a.eligible ? -1 : 1) ||
      b.score - a.score ||
      (a.cost_per_person ?? 1e9) - (b.cost_per_person ?? 1e9)
    );
    out.forEach((item, i) => { item.rank = i + 1; });
    return out;
  }

  // ------------------------------------------------------------------ Load & Render All
  async function loadState(opts = {}) {
    try {
      const payload = await api("/api/state");
      state = {
        listings: payload.listings || [],
        config: payload.config || {},
        routes: payload.routes || {},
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
        compareIds = computeClientScores().filter((x) => x.eligible).slice(0, 3).map((x) => x.listing.id);
      }
      const cityMatch = /^(.*?)\s*\((.+)\)\s*$/.exec(state.config.city || "");
      const cityEl = $("#header-city");
      cityEl.replaceChildren();
      if (cityMatch) cityEl.append(document.createTextNode(`${cityMatch[1]} `), el("span", "quiet", `· ${cityMatch[2]}`));
      else cityEl.textContent = state.config.city || "Any city";
      renderSourceSelect();
      renderWeightsDrawer();
      renderCapsStrip();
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
      const o = el("option", "", s);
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
        renderShortlist();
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
        renderShortlist();
        renderCompare();
        if (mapReady) updateMapMarkers();
      });
      plot.append(el("span", "cap-axis"), past, dots, line, range);
      box.append(head, plot);
      items.append(box);
    });
    const axis = el("div", "cap-ticks");
    axis.setAttribute("aria-hidden", "true");
    for (let t = 0; t <= max; t += max > 60 ? 20 : 15) {
      const tick = el("span", "", t === max ? `${t} min` : String(t));
      tick.style.left = pct(t / max);
      axis.append(tick);
    }
    items.append(axis);
    $("#reset-caps-btn").hidden = Object.keys(capOverrides).length === 0;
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
      const placed = [];
      const near = commuteScaleMax / 32;
      pts.forEach((pt) => {
        let level = 0;
        while (placed.some((q) => q.level === level && Math.abs(q.w - pt.w) < near)) level += 1;
        placed.push({ w: pt.w, level });
        const dot = el("span", "cap-dot");
        dot.dataset.band = capBand(pt.w, pt.cap) || "under";
        dot.style.left = pct(pt.w / commuteScaleMax);
        dot.style.setProperty("--level", String(Math.min(level, 2)));
        dot.title = `${splitTitle(pt.item.listing.title || pt.item.listing.address || "")[0]}: ${Math.round(pt.w)} min`;
        box.append(dot);
      });
    });
  }

  function duplicateSet() {
    const s = new Set();
    (state.duplicateGroups || []).forEach((g) => g.forEach((id) => s.add(id)));
    return s;
  }

  function renderShortlist() {
    const scored = computeClientScores();
    // Update sieve numbers live (including cap slider changes!)
    let afterBudget = 0, afterSpecs = 0, afterCommute = 0;
    scored.forEach((item) => {
      const ex = new Set(item.excluded);
      if (!ex.has("rent")) {
        afterBudget += 1;
        if (!["bedrooms", "bathrooms", "sqft", "pets", "parking", "available_date"].some((k) => ex.has(k))) {
          afterSpecs += 1;
          if (!ex.has("commute")) afterCommute += 1;
        }
      }
    });
    // The sieve in words: what each limit removed, in order, so the arithmetic adds up to the headline
    const headline = $("#sieve-headline");
    headline.textContent = scored.length
      ? `${afterCommute} of ${scored.length} apartments ${afterCommute === 1 ? "passes" : "pass"} every limit`
      : "No listings yet";
    const sieve = $("#sieve-line");
    sieve.replaceChildren();
    const cuts = [
      [scored.length - afterBudget, "over budget"],
      [afterBudget - afterSpecs, "short on specs"],
      [afterSpecs - afterCommute, "over a commute cap"],
    ].filter(([n]) => n > 0);
    if (scored.length && cuts.length) {
      cuts.forEach(([n, label], i) => {
        if (i) sieve.append(document.createTextNode(i === cuts.length - 1 ? " and " : ", "));
        sieve.append(el("b", "", String(n)), document.createTextNode(` ${label}`));
      });
      sieve.append(document.createTextNode("."));
    } else if (scored.length) {
      sieve.textContent = "Nothing is ruled out by the budget, the specs or a commute cap.";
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
        const ex = new Set(item.excluded);
        if (["rent", "bedrooms", "bathrooms", "sqft", "pets", "parking", "available_date"].some((k) => ex.has(k))) return false;
        const pr = item.commute && (item.commute.people || []).find((x) => String(x.person_id) === pid);
        return Boolean(pr && pr.over_cap);
      }).length;
      node.textContent = n ? `rules out ${n}` : "rules out none";
      node.classList.toggle("is-hit", n > 0);
    });
    renderCapDots(scored);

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
      if (scope === "eligible" && !item.eligible) return false;
      if (scope === "shortlist" && ann.status !== "shortlist" && !ACTIVE_STAGES.includes(pipe.stage)) return false;
      if (!keepUnknown && item.needs_check.length > 0) return false;
      if (src && l.source !== src) return false;
      if (q) {
        const hay = [l.title, l.address, l.unit, l.source, ...(l.amenities || [])].filter(Boolean).join(" ").toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    };
    ["eligible", "all", "shortlist"].forEach((scope) => { $(`#scope-n-${scope}`).textContent = String(scored.filter((item) => inScope(item, scope)).length); });
    let visible = scored.filter((item) => inScope(item, scopeFilter));

    if (sortMode === "rent") visible.sort((a, b) => (a.effective_monthly_cost ?? 1e9) - (b.effective_monthly_cost ?? 1e9));
    else if (sortMode === "sqft") visible.sort((a, b) => (num(b.listing.sqft) ?? -1) - (num(a.listing.sqft) ?? -1));
    else if (sortMode === "commute") {
      visible.sort((a, b) => {
        const wa = a.commute && a.commute.complete ? Math.max(...a.commute.people.map((p) => num(p.worst_leg_minutes) || 999)) : 999;
        const wb = b.commute && b.commute.complete ? Math.max(...b.commute.people.map((p) => num(p.worst_leg_minutes) || 999)) : 999;
        return wa - wb;
      });
    } else if (sortMode === "newest") {
      const pr = { new: 0, changed: 1, unchanged: 2 };
      visible.sort((a, b) => (pr[(a.listing.change || {}).kind] ?? 2) - (pr[(b.listing.change || {}).kind] ?? 2));
    }

    const rc = $("#route-context");
    if (state.routes && state.routes.status === "stale") {
      rc.hidden = false;
      rc.textContent = state.routes.message || "Commutes are out of date. Open Brief & sources and compute routes again.";
    } else {
      rc.hidden = true;
    }
    $("#caps-note").textContent = Object.keys(capOverrides).length
      ? "A preview: these caps aren’t saved. Set them for good under Brief & sources."
      : "Each dot is an apartment that passes budget and specs, at that person’s worst leg. Drag a cap to try it.";

    const activeCount = state.listings.filter((l) => ACTIVE_STAGES.includes((l.pipeline || {}).stage)).length;
    $("#pipeline-count").textContent = String(activeCount);
    $("#compare-count").textContent = String(compareIds.length);
    $("#ledger").classList.toggle("is-empty", visible.length === 0);

    const stack = $("#listing-stack");
    stack.replaceChildren();
    const dupIds = duplicateSet();
    visible.forEach((item) => stack.append(buildListingCard(item, dupIds.has(item.listing.id))));
    $("#empty-state").hidden = visible.length > 0;
    if (!visible.length) renderEmptyState(scored, inScope);
  }

  // The four numbers an apartment hunter asks first, each pointing at the apartment that holds it
  function renderKeyNumbers(scored) {
    const passing = scored.filter((x) => x.eligible);
    const box = $("#keynums");
    box.replaceChildren();
    const nameOf = (it) => splitTitle(it.listing.title || it.listing.address || "Untitled")[0];
    const worstOf = (it) => (it.commute && it.commute.complete ? Math.max(...it.commute.people.map((p) => num(p.worst_leg_minutes) || 0)) : null);
    const pick = (list, value, dir) => list.filter((it) => value(it) !== null).sort((a, b) => (dir === "min" ? value(a) - value(b) : value(b) - value(a)))[0] || null;
    const res = residentsCount();
    const cheapest = pick(passing, (it) => it.cost_per_person, "min");
    const quickest = pick(passing, worstOf, "min");
    const roomiest = pick(passing, (it) => (num(it.listing.sqft) !== null ? num(it.listing.sqft) / res : null), "max");
    const tours = scored.filter((it) => (it.listing.pipeline || {}).tour_time && (it.listing.pipeline || {}).stage === "tour_booked");
    const cells = [
      ["Lowest passing rent", cheapest ? `${fmtMoney(cheapest.cost_per_person)}` : "—", cheapest ? " each" : "", cheapest],
      ["Shortest worst commute", quickest ? `${Math.round(worstOf(quickest))}` : "—", quickest ? " min" : "", quickest],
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
      cell.append(el("span", "keynum-label", label), v, el("span", "keynum-sub", it ? nameOf(it) : "Book one in a row’s details"));
      box.append(cell);
    });
  }

  function focusCard(id) {
    let card = document.querySelector(`[data-listing="${CSS.escape(id)}"]`);
    if (!card) {
      setScope("all");
      renderShortlist();
      card = document.querySelector(`[data-listing="${CSS.escape(id)}"]`);
    }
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
      msg.textContent = "Add a property manager or a rental board under Brief & sources and run a collection, or import a JSON file of listings.";
      button("Open brief & sources", "btn-ink", () => switchTab("brief"));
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

  function buildListingCard(item, isDup) {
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
    const addrParts = [l.address, l.unit ? `Unit ${l.unit}` : null, l.source ? `via ${l.source}` : null, isDup ? "also on another source" : null].filter(Boolean);
    if (addrParts.length) {
      const addr = el("p", "card-addr", addrParts.join(" · "));
      if (isDup) addr.title = "The same unit is listed on more than one source. The copies stay separate so you can compare their rent and concessions.";
      body.append(addr);
    }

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
      tbl.innerHTML = "<thead><tr><th>Person</th><th>Mode</th><th>Out / back</th><th>A week</th><th>Cap</th></tr></thead>";
      const tb = el("tbody");
      item.commute.people.forEach((pr) => {
        const cfg = peopleCfg.get(String(pr.person_id)) || {};
        const d = (pr.destinations || [])[0] || {};
        const tr = el("tr");
        tr.append(
          el("td", "", cfg.name || pr.person_id),
          el("td", "", pr.best_mode || "—"),
          el("td", "", d.outbound_minutes != null ? `${Math.round(d.outbound_minutes)} / ${Math.round(d.return_minutes)} min` : "—"),
          el("td", "", pr.weekly_minutes != null ? `${Math.round(pr.weekly_minutes)} min` : "—"),
          el("td", pr.over_cap ? "is-over" : "", pr.max_minutes != null ? (pr.over_cap ? `Over ${pr.max_minutes} min` : `${pr.max_minutes} min`) : "None"),
        );
        tb.append(tr);
      });
      tbl.append(tb);
      left.append(tbl);
    }

    // Right: the stage, the tour and the next step, then where to look next
    const right = el("div", "drawer-block");
    right.append(el("h4", "", "Tour and outreach"));
    const stageRow = el("label", "drawer-stage");
    const stageSel = el("select", "stage-select");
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
    leafletMap = window.L.map("listing-map", { zoomControl: true }).setView([41.8781, -87.6298], 12);
    window.L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap contributors",
      maxZoom: 19,
    }).addTo(leafletMap);
    markerLayer = window.L.layerGroup().addTo(leafletMap);
    landmarkLayer = window.L.layerGroup().addTo(leafletMap);
    mapReady = true;
  }

  function updateMapMarkers() {
    if (!mapReady || !leafletMap) return;
    setTimeout(() => leafletMap.invalidateSize(), 40);
    markerLayer.clearLayers();
    landmarkLayer.clearLayers();

    const scored = computeClientScores();
    const mapped = scored.filter((item) => num(item.listing.lat) !== null && num(item.listing.lon) !== null);
    const missing = scored.length - mapped.length;
    $("#map-status").textContent = `${mapped.length} of ${scored.length} listings on the map` + (missing ? `. ${missing} need an address lookup.` : ". Pick a pin to see its rent and every roommate’s commute.");

    // the tiers from strongest to weakest: the navy, two lighter steps of it, then an empty ring
    const colors = { contact_now: "#0f2e66", strong_next: "#4a68a0", watch: "#98a3b8", ruled_out: "#ffffff" };
    const bounds = [];
    const sidebar = $("#map-sidebar");
    sidebar.replaceChildren();

    mapped.forEach((item) => {
      const l = item.listing;
      const lat = num(l.lat), lon = num(l.lon);
      bounds.push([lat, lon]);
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

      // Sidebar card
      const card = el("div", `map-card${selected ? " is-selected" : ""}`);
      const top = el("div", "map-card-top");
      top.append(el("strong", "", `${item.rank}. ${splitTitle(l.title || l.address)[0]}`), el("span", "map-card-price", `${fmtMoney(item.cost_per_person)} each`));
      card.append(top, el("div", "map-card-sub", [splitTitle(l.title || "")[1], `${l.bedrooms ?? "?"} bd · ${l.bathrooms ?? "?"} ba`, TIER_LABEL[item.tier]].filter(Boolean).join(" · ")));
      if (item.commute && item.commute.people) card.append(commuteLines(item));
      card.addEventListener("click", () => {
        selectedMapId = l.id;
        leafletMap.setView([lat, lon], Math.max(leafletMap.getZoom(), 13));
        updateMapMarkers();
      });
      sidebar.append(card);
    });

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

    if (bounds.length && !selectedMapId) {
      leafletMap.fitBounds(bounds, { padding: [36, 36], maxZoom: 13 });
    }
  }

  // ------------------------------------------------------------------ Compare Tab
  function renderCompare() {
    const wrap = $("#compare-wrap");
    const scored = computeClientScores();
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
      addSection("Commutes", "Worst leg against each cap, out and back");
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
          const band = capBand(worst, cap);
          const frag = document.createDocumentFragment();
          const main = el("span", "commute-cell");
          main.dataset.band = band || "under";
          main.append(el("span", "cell-figure", `${worst} min`), el("span", "commute-cell-mode", ` ${pr.best_mode || ""}`));
          if (band === "over" || band === "tight") main.append(el("span", "band-note", commuteNote(band, worst, cap)));
          frag.append(lines(main));
          frag.append(meter(worst, cap, commuteScaleMax, band, "compare-meter"));
          const sub = [d.outbound_minutes != null ? `${Math.round(d.outbound_minutes)} out, ${Math.round(d.return_minutes)} back` : null, pr.weekly_minutes != null ? `${Math.round(pr.weekly_minutes)} min a week` : null].filter(Boolean).join(" · ");
          if (sub) frag.append(el("span", "cell-sub", sub));
          return frag;
        }, { best: best(legs.map((pr) => (pr ? num(pr.worst_leg_minutes) : null)), "min"), note: "Shortest", labelSub: cap != null ? `cap ${cap} min` : "no cap" });
      });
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
    const scored = computeClientScores();
    const groups = {
      tours: scored.filter((x) => ["tour_booked", "toured", "applied", "signed"].includes((x.listing.pipeline || {}).stage)),
      active: scored.filter((x) => ["contacted", "replied"].includes((x.listing.pipeline || {}).stage)),
      ready: scored.filter((x) => ["found", "verified"].includes((x.listing.pipeline || {}).stage || "found") && x.tier !== "ruled_out"),
    };

    // the columns carry their own counts; the one number they don't is how many were still live at the last check
    const live = state.listings.filter((l) => (l.pipeline || {}).live_status === "active").length;
    $("#pipeline-sub").textContent = `Replies, booked tours and follow-ups in one place. ${live ? `${live} ${live === 1 ? "listing was" : "listings were"} still live at the last recheck. ` : ""}Goldblum never sends an email or an application for you.`;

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
      list.forEach((it) => {
        const l = it.listing;
        const p = l.pipeline || {};
        const card = el("div", "pipe-card");
        const title = el("div", "pipe-card-title");
        title.append(el("span", "rank", String(it.rank)), document.createTextNode(splitTitle(l.title || l.address)[0]));
        card.append(title, el("div", "pipe-card-meta", `${fmtMoney(it.cost_per_person)} each · ${fmtMoney(it.effective_monthly_cost)}/mo`));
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
      list.append(el("div", "source-item", "No HTTP sources configured yet. Add a local AppFolio, ManageBuilding, ShowMojo, Craigslist, or JSON URL below."));
    } else {
      sources.forEach((s) => {
        const run = latest.get(s.id);
        const row = el("div", "source-item");
        const left = el("span");
        const dot = el("span", "source-dot");
        dot.dataset.status = run ? run.status : "ready";
        left.append(dot, el("strong", "", s.name || s.id), document.createTextNode(` (${s.adapter})`));
        const right = el("span", "muted-note", run ? `${run.status} · ${run.count} listings` : s.enabled ? "Ready" : "Disabled");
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

  // ------------------------------------------------------------------ Event Bindings
  function bindEvents() {
    $$(".tab-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
    $$("[data-tab-link]").forEach((b) => b.addEventListener("click", (e) => { e.preventDefault(); switchTab(b.dataset.tabLink); }));

    $$("[data-scope]").forEach((b) => b.addEventListener("click", () => {
      setScope(b.dataset.scope);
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
      $(s).addEventListener("input", renderShortlist);
      $(s).addEventListener("change", renderShortlist);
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
      compareIds = computeClientScores().slice(0, 3).map((x) => x.listing.id);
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

    const triggerCollect = async () => {
      const btns = [$("#top-refresh-btn"), $("#run-collect-btn")];
      btns.forEach((b) => { b.disabled = true; });
      setNotice("Running bounded source collection…");
      try {
        const res = await api("/api/collect", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
        setNotice(res.message, res.status === "no_sources" ? "warning" : res.status === "error" ? "error" : undefined);
        await loadState({ preserveForms: true, keepWeights: true });
      } catch (err) { setNotice(err.message, "error"); }
      finally { btns.forEach((b) => { b.disabled = false; }); }
    };
    $("#top-refresh-btn").addEventListener("click", triggerCollect);
    $("#run-collect-btn").addEventListener("click", triggerCollect);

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
        st.textContent = `Saved (${res.config.timezone}, ${res.config.currency}).`;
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
  loadState();
})();
