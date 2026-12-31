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

  let activeTab = "homes";
  let activePreset = "balanced";
  let liveWeights = { rent: 8, commute: 9, bathrooms: 6, space: 5, evidence: 4 };
  let capOverrides = {}; // person_id -> minutes (live what-if slider)
  let compareIds = [];
  let leafletMap = null;
  let markerLayer = null;
  let landmarkLayer = null;
  let mapReady = false;
  let mapFitted = false; // the opening view is set, and holds until the homes or the shading are switched
  let mapMoved = false; // someone dragged or zoomed, so a resize leaves the view alone
  let zone = null; // the commute area: {people, grid, fields, overlay}, asked for once and only when switched on
  let draftPeople = [];
  const PAGE = 40; // rows drawn at a time: a full search holds hundreds of homes
  let rowLimit = PAGE;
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

  const unsaid = (item) => item.needs_check.filter((f) => !["commute", "income_restricted", "short_stay", "per_bed"].includes(f)).map((f) => FIELD_LABEL[f] || f.replace(/_/g, " "));
  const isUntimed = (item) => item.eligible && item.needs_check.includes("commute");
  const FIELD_LABEL = { sqft: "sq ft", bathrooms: "baths", available_date: "move-in date", pets: "pet policy", rent: "rent" };
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  const freeNow = (date) => fmtDate(date) === "now" || new Date(`${String(date).slice(0, 10)}T00:00`) <= Date.now();
  function fmtDate(value) {
    if (!value) return "";
    const s = String(value).trim();
    if (/^now$/i.test(s)) return "now";
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
    if (!m) return s;
    const label = `${MONTHS[Number(m[2]) - 1]} ${Number(m[3])}`;
    const days = (new Date(`${s.slice(0, 10)}T12:00`) - Date.now()) / 864e5;
    return Math.abs(days) < 300 ? label : `${label}, ${m[1]}`;
  }

  // "Sunlit Corner Loft · South Loop" -> ["Sunlit Corner Loft", "South Loop"]
  function splitTitle(title) {
    const parts = String(title).split(" · ");
    return [parts[0], parts.slice(1).join(" · ")];
  }

  const stageLabel = (value) => (STAGES.find(([v]) => v === value) || [null, String(value || "").replace(/_/g, " ")])[1];

  const ACTIVE_STAGES = ["contacted", "replied", "tour_booked", "toured", "applied", "signed"];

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
  // A trip past its limit rounds up, so 30.2 with a limit of 30 never reads as 30
  const shownMinutes = (value, limit) => (capBand(value, limit) === "over" ? Math.ceil(value) : Math.round(value));

  // Each person's share of the most the place may cost, which is the figure that rules apartments out
  function budgetEach() {
    const search = state.config.search || {};
    return num(search.max_rent) !== null ? num(search.max_rent) / residentsCount() : num(search.budget_per_person);
  }

  function setNotice(msg, tone) {
    const box = $("#notice");
    box.textContent = msg || "";
    box.hidden = !msg;
    if (tone) box.dataset.tone = tone;
    else delete box.dataset.tone;
  }

  // One press takes an apartment off the list, so the way back is right there
  let undoTimer = 0;
  function offerUndo(words, undo) {
    const box = $("#undo");
    const back = el("button", "text-btn is-link", "Undo");
    back.type = "button";
    back.addEventListener("click", () => { box.hidden = true; undo(); });
    box.replaceChildren(el("span", "", words), back);
    box.hidden = false;
    clearTimeout(undoTimer);
    undoTimer = setTimeout(() => { if (!box.contains(document.activeElement)) box.hidden = true; }, 12000);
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
  const townName = () => String(state.config.city || "").split(",")[0].trim();
  // Some sites give an address and no headline, and some ads give neither, only the city
  function namesOf(l) {
    const names = l.title ? splitTitle(l.title) : [l.address ? streetOf(l) : "Untitled listing", ""];
    return townName() && names[0].toLowerCase() === townName().toLowerCase() ? [`Somewhere in ${townName()}`, ""] : names;
  }
  const nameOf = (item) => namesOf(item.listing)[0];

  const SITES_IN_CHROME = { zillow: "Zillow", realtor: "Realtor.com", redfin: "Redfin", rentcafe: "RentCafe", zumper: "Zumper", apartments: "Apartments.com" };

  function sourceName(id) {
    const source = (state.config.sources || []).find((s) => s.id === id);
    const name = source && source.name && (townName() && source.name.split(` ${townName()}`)[0]) || (source && source.name); // "Craigslist Chicago apartments" is Craigslist
    return name || SITES_IN_CHROME[String(id).replace(/-window$/, "")] || id || "another site";
  }

  // One row per home, in rank order. A home listed on several sites appears once and carries its copies in also_on.
  function computeHomes() {
    const key = JSON.stringify([liveWeights, capOverrides, state.config.search]);
    if (scoreCache.state === state && scoreCache.key === key) return scoreCache.homes;
    const homes = Rank.scoreAll(state, { weights: liveWeights, caps: capOverrides, search: state.config.search }).filter((x) => x.group_lead === x.listing_id);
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
    if (amenities.includes("Room in a shared home")) warnings.push("One room, not the whole place");
    if (amenities.includes("Furnished short stay")) warnings.push("Furnished short stay. Ask what a longer lease costs");
    if (amenities.includes("Price may be per bed")) warnings.push("May be the price of one bed. Smaller apartments here cost far more");
    const flags = [...warnings];
    if (item.price_flag) warnings.push(item.price_flag.note);
    if (averagedCost(item) !== null) reasons.push(`Averages ${fmtMoney(averagedCost(item) / residentsCount())} each with ${plural(num(row.concession_months), "month")} free`);
    if (each !== null && budget !== null) {
      const diff = budget - each;
      if (diff >= 50) reasons.push(`${fmtMoney(diff)} each under budget`);
      else if (diff < 0) warnings.push(`${fmtMoney(-diff)} each over budget`);
    }
    if (commute && commute.over_cap_count > 0) {
      const names = personNames();
      const over = commute.people.filter((p) => p.over_cap).map((p) => `${names.get(String(p.person_id)) || p.person_id} (${shownMinutes(p.worst_leg_minutes, num(p.max_minutes))} min)`);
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
    if (unsaid(item).length) warnings.push(`Verify the ${unsaid(item).join(", ")}`);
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
      if (saving) await saveLimits(); // a limit still waiting to be saved would be lost to the answer
      const payload = await api("/api/state");
      state = {
        listings: payload.listings || [],
        config: payload.config || {},
        picks: payload.picks || {},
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
      capOverrides = {};
      const start = snapshot();
      if (!view.start || opts.searched) view.start = start;
      if (state.config.weights && !opts.keepWeights) {
        liveWeights = { ...liveWeights, ...state.config.weights };
        const same = Object.entries(state.weightPresets).find(([, w]) => Object.keys(w).every((k) => Number(w[k]) === Number(liveWeights[k])));
        activePreset = same ? same[0] : "custom";
      }
      syncCompare();
      galleries.forEach((urls, id) => { if (!urls.length) galleries.delete(id); }); // a new search may have found some
      document.body.classList.toggle("no-photos", !state.listings.some((l) => l.photo_url));
      const cityMatch = /^(.*?)\s*\((.+)\)\s*$/.exec(state.config.city || "");
      const cityEl = $("#header-city");
      cityEl.replaceChildren();
      if (cityMatch) cityEl.append(document.createTextNode(`${cityMatch[1]} `), el("span", "quiet", `· ${cityMatch[2]}`));
      else cityEl.textContent = state.config.city || "Any city";
      renderSourceSelect();
      renderZoneSelect();
      renderHomes();
      renderCompare();
      renderSaved();
      if (!opts.preserveForms) {
        renderBriefForm({ afresh: opts.afresh });
        if (!opts.keepHousehold) renderHouseholdForm(); // roommates added there and not saved yet stay
      }
      renderSourcesPanel();
      if (activeTab === "homes") ensureMap();
      if (!startSkipped && !runActive && ((demo && demo.setup) || state.config.filled_by_agent || (!state.config.city && !state.listings.length))) openStart();
    } catch (err) {
      setNotice(`Could not load workspace: ${err.message}`, "error");
    }
  }

  // Compare follows the saved apartments: a new one joins while there is room, and one that is put away leaves.
  // One that was unticked stays out, here and after a reload.
  let compareSeen = null; // every saved apartment that has already had its chance to join
  // Shows what was just recorded about one listing. Reading a whole city again for it would freeze the page for seconds.
  function marked(id, { marks }) {
    const row = state.listings.find((l) => String(l.id) === String(id));
    if (!row) return;
    Object.assign(row, { annotation: marks.annotation, pipeline: marks.pipeline });
    state.events = marks.events;
    scoreCache = { key: null, state: null, homes: [] };
    syncCompare();
    renderHomes();
    renderCompare();
    renderSaved();
  }

  function syncCompare() {
    if (!state.listings.length) return;
    if (!compareSeen) {
      let kept = {};
      try { kept = (!demo && JSON.parse(remembers("goldblum-compare"))) || {}; } catch (_) { /* written by hand or cut short */ }
      compareSeen = new Set(kept.seen || []);
      compareIds = kept.ids || [];
    }
    const saved = computeHomes().filter(isSaved).map((x) => x.listing.id);
    compareIds = compareIds.filter((id) => saved.includes(id));
    saved.forEach((id) => { if (!compareSeen.has(id) && compareIds.length < 4) compareIds.push(id); });
    compareSeen = new Set(saved);
    keepCompare();
  }
  function keepCompare() {
    if (!demo) remembers("goldblum-compare", JSON.stringify({ ids: compareIds, seen: [...(compareSeen || [])] }));
  }

  // Tabs and an open apartment are steps the browser's Back button can undo
  function visitStep(step, how) {
    const now = history.state || {};
    if (now.tab === step.tab && (now.id || null) === (step.id || null)) return;
    history[how](step, "", `#${step.tab}`);
  }

  function switchTab(tab, { step = "pushState" } = {}) {
    activeTab = tab;
    closePop();
    document.body.dataset.tab = tab;
    $$(".tab-btn").forEach((b) => {
      const on = b.dataset.tab === tab;
      b.classList.toggle("is-active", on);
      b.setAttribute("aria-selected", String(on));
    });
    $$(".tab-panel").forEach((p) => { p.hidden = p.dataset.panel !== tab; });
    if (step) visitStep({ tab, id: tab === "homes" ? selectedId : null }, step);
    window.scrollTo(0, 0);
    if (tab === "homes") ensureMap();
    if (tab === "compare") renderCompare();
    if (tab === "saved") renderSaved();
  }

  function goBack({ state: step }) {
    const tab = (step && step.tab) || TABS[location.hash.slice(1)] || "homes";
    const id = (step && step.id) || null;
    closePop();
    if (tab !== activeTab) switchTab(tab, { step: null });
    if (tab === "homes" && id !== selectedId) { if (id) showDetail(id); else hideDetail(); }
  }

  function renderSourceSelect() {
    const known = new Set(state.listings.map((l) => l.source));
    if (!known.has(view.source)) view.source = "";
  }

  // ------------------------------------------------------------------ The limits: one bar of filters, each opening one small panel
  const limits = () => state.config.search || {};
  const people = () => state.config.people || [];
  const capOf = (p) => capOverrides[p.id] ?? num(p.max_minutes) ?? 45;
  const plural = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : many || `${one}s`}`;
  const view = { source: "", known: false, inMap: false, each: true, misses: false, start: null }; // what this page remembers and nobody saves

  const FILTERS = {
    rent: {
      title: "Rent a month",
      value() {
        const { min, max } = rentRange();
        const each = residentsCount() > 1 && view.each ? " each" : "";
        if (min === null && max === null) return "Any";
        if (min === null) return `Up to ${fmtMoney(max)}${each}`;
        return max === null ? `${fmtMoney(min)}+${each}` : `${fmtMoney(min)} to ${fmtMoney(max)}${each}`;
      },
      body: rentPanel,
    },
    beds: { title: "Bedrooms", value: () => atLeast(limits().min_bedrooms), body: () => steps("min_bedrooms", [null, 1, 2, 3, 4, 5]) },
    baths: { title: "Bathrooms", value: () => atLeast(limits().min_bathrooms), body: () => steps("min_bathrooms", [null, 1, 1.5, 2, 2.5, 3]) },
    commute: {
      title: "Longest commute",
      value() {
        const all = people();
        if (!all.length) return "Add workplaces";
        if (all.length > 3) return `${all.length} people, ${Math.min(...all.map(capOf))} to ${Math.max(...all.map(capOf))} min`;
        return `${all.map((p) => `${p.name || p.id} ${capOf(p)}`).join(", ")} min`;
      },
      body: commutePanel,
    },
    space: { title: "Square feet", value: () => (num(limits().min_sqft) ? `${limits().min_sqft.toLocaleString()}+` : "Any"), body: spacePanel },
    move: { title: "Move in by", value: () => (limits().move_in_date ? fmtDate(limits().move_in_date) : "Any date"), body: movePanel },
    more: {
      title: "More limits",
      value() {
        const s = limits();
        const set = [s.pets_required ? "pets" : "", s.parking_required ? "parking" : "",
          s.income_restricted === "exclude" ? "no income limits" : "", view.known ? "all facts known" : "", view.source ? sourceName(view.source) : ""].filter(Boolean);
        return set.length > 2 ? `${set.length} set` : set.join(", ") || "None";
      },
      body: morePanel,
    },
    best: { title: "What is a best match?", body: bestPanel },
    pool: { title: "What was searched", body: poolPanel },
  };

  const atLeast = (v) => (num(v) ? `${v}+` : "Any");

  const rentUpsideDown = () => num(limits().min_rent) !== null && num(limits().max_rent) !== null && limits().min_rent > limits().max_rent;
  function rentRange() {
    const share = view.each ? residentsCount() : 1;
    const part = (v) => (num(v) === null ? null : Math.round(v / share));
    return { min: part(limits().min_rent), max: part(limits().max_rent) };
  }

  /* Every change to a limit goes through here: the list answers at once, and the search is saved a moment later. */
  function changeLimits(changes) {
    state.config.search = { ...limits(), ...changes };
    limitsChanged();
  }

  function limitsChanged() {
    rowLimit = PAGE;
    syncForms();
    rerank();
    saveSoon();
  }

  let saving = 0;
  let unsaved = false; // the notice on show is about limits that did not save
  function saveSoon() {
    clearTimeout(saving);
    saving = setTimeout(saveLimits, 500);
  }
  const limitsToSave = () => ({ ...state.config, people: people().map((p) => ({ ...p, max_minutes: capOverrides[p.id] ?? p.max_minutes ?? null })) });
  async function saveLimits() {
    clearTimeout(saving);
    saving = 0;
    try {
      await post("/api/config", limitsToSave());
      if (unsaved) setNotice("");
      unsaved = false;
    } catch (err) {
      setNotice(`Your limits are not saved yet: ${err.message}`, "warning");
      unsaved = true;
    }
  }
  // Closing or reloading the page right after a change still saves it
  function saveOnLeaving() {
    if (!saving || demo) return;
    clearTimeout(saving);
    saving = 0;
    fetch("/api/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(limitsToSave()), keepalive: true });
  }

  const snapshot = () => JSON.stringify([limits(), people().map((p) => [p.id, capOf(p)])]);
  function resetLimits() {
    const [search, caps] = JSON.parse(view.start);
    state.config.search = search;
    capOverrides = Object.fromEntries(caps);
    Object.assign(view, { source: "", known: false });
    keepToMap(false);
    $("#search-input").value = "";
    closePop();
    limitsChanged();
  }

  // A wider search than the one that was collected: the list can only show homes already found
  function isWider() {
    if (demo || !view.start) return false;
    const [was] = JSON.parse(view.start);
    const now = limits();
    const more = (a, b) => num(a) !== null && (num(b) === null || b > a);
    const less = (a, b) => (num(b) ?? 0) < (num(a) ?? 0);
    return more(was.max_rent, now.max_rent) || less(was.min_bedrooms, now.min_bedrooms);
  }

  function renderFilterBar() {
    $("#people-box .filter-value").textContent = plural(residentsCount(), "person", "people");
    $$(".filter[data-filter]").forEach((b) => { b.querySelector(".filter-value").textContent = FILTERS[b.dataset.filter].value(); });
    $("#reset-btn").hidden = !view.start || (snapshot() === view.start && !view.known && !view.source && !view.inMap);
  }

  // ---- the small panel under a filter; on a phone it is a sheet at the foot of the screen
  let popFor = null;
  function openPop(button) {
    const filter = FILTERS[button.dataset.filter];
    if (popFor === button) { closePop(); return; }
    closePop();
    popFor = button;
    button.setAttribute("aria-expanded", "true");
    $("#pop-title").textContent = filter.title;
    $("#pop-body").replaceChildren(filter.body());
    $("#pop").hidden = false;
    placePop();
    popCount();
    const first = $("#pop-body").querySelector("[aria-checked='true'], [aria-pressed='true'], input, button");
    if (first && !matchMedia("(max-width: 760px)").matches) first.focus({ preventScroll: true });
  }
  function placePop() {
    if (!popFor) return;
    const pop = $("#pop");
    const at = popFor.getBoundingClientRect();
    pop.style.top = `${at.bottom + 8}px`;
    pop.style.left = `${Math.max(12, Math.min(at.left, document.documentElement.clientWidth - pop.offsetWidth - 12))}px`;
  }
  function closePop(focus) {
    if (!popFor) return;
    popFor.setAttribute("aria-expanded", "false");
    if (focus) popFor.focus({ preventScroll: true });
    popFor = null;
    $("#pop").hidden = true;
  }
  function popCount() {
    if (!popFor) return;
    const n = computeHomes().filter((x) => x.passes && !isDropped(x) && matchesView(x)).length;
    $("#pop-done").textContent = ["best", "pool"].includes(popFor.dataset.filter) ? "Done" : n ? `Show ${plural(n, "apartment")}` : "No apartments fit";
  }

  // One choice out of a few, as buttons in a row
  function segments(label, options, chosen, pick) {
    const box = el("div", "segments");
    box.setAttribute("role", "radiogroup");
    box.setAttribute("aria-label", label);
    options.forEach(([value, text]) => {
      const b = el("button", "segment", text);
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", String(value === chosen));
      b.addEventListener("click", () => {
        box.querySelectorAll(".segment").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
        pick(value);
      });
      box.append(b);
    });
    return box;
  }

  function steps(key, values) {
    const now = num(limits()[key]) || null;
    const all = now === null || values.includes(now) ? values : [...values, now].sort((a, b) => (a ?? 0) - (b ?? 0));
    const frag = document.createDocumentFragment();
    frag.append(segments("At least", all.map((v) => [v, v === null ? "Any" : `${v}+`]), now, (v) => changeLimits({ [key]: v })));
    return frag;
  }

  function moneyField(label, value, placeholder, change) {
    const wrap = el("label", "field");
    const input = document.createElement("input");
    Object.assign(input, { type: "number", min: "0", step: "25", inputMode: "numeric", placeholder, value: value ?? "" });
    input.addEventListener("input", () => change(input.value === "" ? null : num(input.value)));
    wrap.append(el("span", "", label), input);
    return wrap;
  }

  function rentPanel() {
    const box = el("div", "pop-stack");
    const res = residentsCount();
    const draw = () => {
      box.replaceChildren();
      const share = view.each ? res : 1;
      const range = rentRange();
      if (res > 1) box.append(segments("Count the rent", [[true, "Per person"], [false, "Whole place"]], view.each, (v) => { view.each = v; draw(); renderFilterBar(); }));
      const row = el("div", "grid-2");
      const note = el("p", "sec-note");
      const say = () => {
        const max = num(limits().max_rent);
        note.textContent = rentUpsideDown() ? "The lowest is above the highest, so nothing can fit." : (res > 1 && max !== null ? `${view.each ? `${fmtMoney(max)} for the whole place, split ${res} ways` : `${fmtMoney(max / res)} each, split ${res} ways`}. ` : "") + "Counts monthly fees. Free months don’t lower it.";
      };
      row.append(
        moneyField("At least", range.min, "No minimum", (v) => { changeLimits({ min_rent: v === null ? null : v * share }); say(); }),
        moneyField("At most", range.max, "No maximum", (v) => { changeLimits({ max_rent: v === null ? null : v * share, budget_per_person: v === null ? null : (v * share) / res }); say(); }),
      );
      say();
      box.append(row, note);
    };
    draw();
    return box;
  }

  function commutePanel() {
    const box = el("div", "pop-stack");
    if (!people().length) {
      box.append(el("p", "sec-note", "Add where each of you works and every apartment gets a commute time."));
    } else {
      box.append(el("p", "sec-note", "Door to door, the longer of the trip there and the trip back. Apartments past anyone’s limit drop off the list."));
    }
    people().forEach((p) => {
      const row = el("div", "cap");
      const head = el("div", "cap-head");
      const work = String((((p.destinations || [])[0] || {}).name) || "").replace(/\s*\(landmark\)$/, "");
      const who = el("span", "cap-who");
      who.append(el("b", "", p.name || p.id), el("span", "", work ? `to ${work}` : "works from home"));
      const out = el("output", "cap-val", `${capOf(p)} min`);
      head.append(who, out);
      const range = document.createElement("input");
      Object.assign(range, { type: "range", className: "range", min: "10", max: String(Math.max(90, capOf(p))), step: "5" });
      range.value = String(capOf(p));
      range.setAttribute("aria-label", `${p.name || p.id}: longest commute in minutes`);
      setRangeFill(range);
      const hint = el("p", "cap-hint");
      hint.dataset.person = String(p.id);
      range.addEventListener("input", () => {
        capOverrides[p.id] = Number(range.value);
        out.textContent = `${range.value} min`;
        setRangeFill(range);
        limitsChanged();
      });
      hint.addEventListener("click", (e) => {
        if (!e.target.closest("button")) return;
        range.value = String(Math.ceil((capOf(p) + Number(hint.dataset.minutes)) / 5) * 5);
        range.dispatchEvent(new Event("input"));
      });
      row.append(head, range, hint);
      box.append(row);
    });
    const change = el("button", "text-btn is-link", people().length ? "Change who commutes where" : "Add workplaces");
    change.type = "button";
    change.addEventListener("click", () => { closePop(); openStart(); });
    box.append(change);
    requestAnimationFrame(capHints);
    return box;
  }

  // Under each slider: what this person's limit costs, and the smallest change that would add homes
  function capHints() {
    const homes = computeHomes();
    $$(".cap-hint").forEach((node) => {
      const more = Rank.stretch(homes, node.dataset.person);
      const n = homes.filter((x) => passesSpecs(x) && x.commute && (x.commute.people || []).some((q) => String(q.person_id) === node.dataset.person && q.over_cap)).length;
      node.replaceChildren(document.createTextNode(n ? `Rules out ${plural(n, "apartment")}. ` : "Rules out no apartments."));
      if (!more) return;
      node.dataset.minutes = String(more.minutes);
      const b = el("button", "text-btn is-link", `${more.minutes} more minutes adds ${more.homes}`);
      b.type = "button";
      node.append(b);
    });
  }

  function movePanel() {
    const box = el("div", "pop-stack");
    const wrap = el("label", "field");
    const input = document.createElement("input");
    input.type = "date";
    input.value = limits().move_in_date || "";
    input.addEventListener("input", () => changeLimits({ move_in_date: input.value || null }));
    wrap.append(el("span", "", "You need to be in by"), input);
    const any = el("button", "text-btn is-link", "Any date");
    any.type = "button";
    any.addEventListener("click", () => { input.value = ""; changeLimits({ move_in_date: null }); });
    box.append(wrap, el("p", "sec-note", "Shows apartments free on or before that day. Apartments that don’t give a date stay, marked to check."), any);
    return box;
  }

  function spacePanel() {
    const box = el("div", "pop-stack");
    const size = el("label", "field");
    const sqft = document.createElement("input");
    Object.assign(sqft, { type: "number", min: "0", step: "50", inputMode: "numeric", placeholder: "Any size", value: num(limits().min_sqft) ?? "" });
    sqft.addEventListener("input", () => changeLimits({ min_sqft: num(sqft.value) }));
    size.append(el("span", "", "At least"), sqft);
    const silent = computeHomes().filter((x) => num(x.listing.sqft) === null).length;
    box.append(size);
    if (silent) box.append(el("p", "sec-note", `${plural(silent, "listing")} ${silent === 1 ? "doesn’t" : "don’t"} give a size. They stay on the list under “might fit”.`));
    return box;
  }

  function morePanel() {
    const box = el("div", "pop-stack");
    const tick = (label, on, change) => {
      const wrap = el("label", "check");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = on;
      input.addEventListener("change", () => change(input.checked));
      wrap.append(input, el("span", "", label));
      return wrap;
    };
    const s = limits();
    box.append(
      tick("Pets allowed", s.pets_required === true, (v) => changeLimits({ pets_required: v })),
      tick("Has parking", s.parking_required === true, (v) => changeLimits({ parking_required: v })),
      tick("Leave out apartments with income limits", s.income_restricted === "exclude", (v) => changeLimits({ income_restricted: v ? "exclude" : null })),
      tick("Leave out apartments missing a fact you asked for", view.known, (v) => { view.known = v; rerank(); }));
    const sources = [...new Set(state.listings.map((l) => l.source).filter(Boolean))].sort();
    if (sources.length > 1) {
      const wrap = el("label", "field");
      const select = document.createElement("select");
      [["", "Every site"], ...sources.map((id) => [id, sourceName(id)])].forEach(([v, text]) => { const o = el("option", "", text); o.value = v; select.append(o); });
      select.value = view.source;
      select.addEventListener("input", () => { view.source = select.value; rerank(); });
      wrap.append(el("span", "", "Listed on"), select);
      box.append(wrap);
    }
    return box;
  }

  const PRESETS = [["balanced", "A bit of everything"], ["commute", "Short commutes"], ["budget", "Low rent"], ["space", "Space and bathrooms"]];
  function bestPanel() {
    const box = el("div", "pop-stack");
    box.append(el("p", "sec-note", "Your limits decide which apartments are on the list. Best match only decides the order: it adds up the rent, everyone’s commute, bathrooms and space. What matters most to you?"));
    const list = el("div", "choice-list");
    list.setAttribute("role", "radiogroup");
    list.setAttribute("aria-label", "What matters most");
    const options = activePreset === "custom" ? [...PRESETS, ["custom", "Your own weights, from the settings file"]] : PRESETS;
    options.forEach(([id, text]) => {
      const b = el("button", "choice", text);
      b.type = "button";
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", String(id === activePreset));
      b.addEventListener("click", async () => {
        if (!state.weightPresets[id]) return;
        activePreset = id;
        liveWeights = { ...state.weightPresets[id] };
        list.querySelectorAll(".choice").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
        $("#sort-select").value = "score";
        rerank();
        try { await post("/api/weights", { weights: liveWeights }); } catch (err) { setNotice(err.message, "error"); }
      });
      list.append(b);
    });
    box.append(list);
    return box;
  }

  // Redraw at most once a frame while a slider moves
  let frame = 0;
  function rerank() {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      renderHomes();
      popCount();
      capHints();
      if (activeTab === "compare") renderCompare();
      if (activeTab === "saved") renderSaved();
    });
  }

  // ------------------------------------------------------------------ Homes: the list
  function matchesView(item) {
    const l = item.listing;
    if (view.known && item.needs_check.length) return false;
    if (view.inMap && !onScreen(l)) return false;
    if (view.source && l.source !== view.source && !item.also_on.some((c) => c.source === view.source)) return false;
    const q = $("#search-input").value.trim().toLowerCase();
    if (!q) return true;
    return [l.title, l.address, l.unit, sourceName(l.source), ...item.also_on.map((c) => sourceName(c.source)), ...(l.amenities || [])].filter(Boolean).join(" ").toLowerCase().includes(q);
  }

  // Each limit a home breaks, in words: "$85 each over your limit", "Morgan 4 min over"
  function missesOf(item) {
    const l = item.listing;
    const s = limits();
    const names = personNames();
    const res = residentsCount();
    const each = res > 1 ? " each" : "";
    const short = { bedrooms: "bedroom", bathrooms: "bathroom" };
    return item.excluded.flatMap((field) => {
      if (field === "rent") {
        const over = num(s.max_rent) !== null && item.effective_monthly_cost > s.max_rent;
        const gap = Math.abs(item.effective_monthly_cost - (over ? s.max_rent : s.min_rent));
        const share = gap / res >= 1 ? `${fmtMoney(gap / res)}${each}` : `${fmtMoney(Math.max(1, gap))} in all`; // never "$0 each over"
        return [`${share} ${over ? "over" : "under"} your ${over ? "limit" : "minimum"}`];
      }
      if (short[field]) return [`Only ${plural(num(l[field]), short[field])}`];
      if (field === "sqft") return [`Only ${Math.round(l.sqft).toLocaleString()} sq ft`];
      if (field === "available_date") return [`Not free until ${fmtDate(l.available_date)}`];
      if (field === "commute") {
        const over = item.commute.people.filter((p) => p.over_cap).map((p) => `${names.get(String(p.person_id)) || p.person_id} ${p.rough ? "about " : ""}${Math.ceil(p.worst_leg_minutes - p.max_minutes)} min over`);
        return [...over, ...(item.commute.no_trip_people || []).map((id) => `No trip found for ${names.get(String(id)) || id}`)];
      }
      return [{ pets: "No pets", parking: "No parking", income_restricted: "Has income limits" }[field] || field];
    });
  }

  // One limit missed, and by no more than a tenth of it. A missing bedroom is never close.
  const isClose = (item) => item.excluded.length === 1 && gapOf(item) <= 0.1;
  // The minutes under the card already say who is over
  const onlyCommuteOver = (item) => item.excluded.length === 1 && item.excluded[0] === "commute" && !(item.commute.no_trip_people || []).length;
  // What you'd get for bending: the side of the trade the missed limit doesn't show
  function noteOf(item) {
    const trade = tradeOf(item);
    return onlyCommuteOver(item) ? trade && trade.replace(/^but (.)/, (_, c) => c.toUpperCase()) : [...missesOf(item), trade].filter(Boolean).join(", ");
  }
  // Only what is past a limit is red. What you'd get for bending is good news.
  const noteLine = (item) => el("p", `home-note${onlyCommuteOver(item) ? "" : " is-over"}`, noteOf(item));
  function tradeOf(item) {
    if (!isClose(item)) return "";
    if (item.excluded[0] === "rent") {
      const people = item.commute.people;
      return people.length && people.every((p) => p.worst_leg_minutes <= p.max_minutes * 0.75) ? "but every commute is well under its limit" : "";
    }
    const under = num(limits().max_rent) === null || item.effective_monthly_cost === null ? 0 : limits().max_rent - item.effective_monthly_cost;
    return item.excluded[0] === "commute" && under >= 60 ? `but rent is ${fmtMoney(under / residentsCount())} a month below ${residentsCount() > 1 ? "each person’s" : "your"} limit` : "";
  }

  // ---- how a pile of ads became this list, from the ads this search really saved
  const notSaved = () => (state.status && state.status.not_saved) || {};
  const farOutside = () => Object.values(notSaved()).reduce((sum, n) => sum + n, 0);
  const siteCounts = () => {
    if (state.status.ads) return Object.entries(state.status.ads); // a saved city keeps one row for each home, and how many ads they came from
    const count = new Map();
    state.listings.forEach((l) => count.set(l.source, (count.get(l.source) || 0) + 1));
    Object.entries(notSaved()).forEach(([id, n]) => count.set(id, (count.get(id) || 0) + n));
    return [...count].sort((a, b) => b[1] - a[1]);
  };
  function renderPool(scored) {
    const live = scored.filter((x) => !isDropped(x));
    const count = (test) => live.filter(test).length;
    $("#pool").hidden = !state.listings.length;
    // The first number is the listings that are left once an apartment on several sites counts once. The total before that is in the panel.
    const sites = plural(siteCounts().length, "site");
    const repeats = siteCounts().reduce((sum, [, n]) => sum + n, 0) - farOutside() > scored.length;
    $("#pool").replaceChildren(...[
      [scored.length, `listings on ${sites}${repeats ? ", repeats joined" : ""}`],
      [count((x) => !x.eligible), "ruled out"],
      [scored.length - live.length, "you passed on"],
      [count(isUntimed), "not timed yet"],
      [count(Rank.mightFit), "might fit"],
      [count((x) => x.passes), "fit", "is-fit"],
    ].filter(([n, , cls], at) => n || !at || cls).map(([n, words, cls]) => {
      const step = el("span", `pool-step ${cls || ""}`);
      step.append(el("b", "", n.toLocaleString()), document.createTextNode(` ${words}`));
      return step;
    }));
  }
  function poolPanel() {
    const box = el("div", "pop-stack");
    const scored = computeHomes();
    const out = scored.filter((x) => !x.eligible && !isDropped(x));
    const table = (title, rows) => {
      const dl = el("dl", "pool-table");
      rows.forEach(([k, v]) => dl.append(el("dt", "", k), el("dd", "", String(v))));
      box.append(el("h3", "", title), dl);
    };
    const copies = state.listings.length - scored.length;
    const read = siteCounts().reduce((sum, [, n]) => sum + n, 0);
    table(`${read.toLocaleString()} listings read, counting repeats`, [...siteCounts().map(([id, n]) => [sourceName(id), n.toLocaleString()]), ...(farOutside() ? [["Far outside your limits, so not kept", `−${farOutside().toLocaleString()}`]] : []), ...(copies ? [["Same apartment advertised twice", `−${copies}`]] : [])]);
    const why = [["rent", "Over the rent limit"], ["commute", "Someone’s commute is too long"], ["bedrooms", "Too few bedrooms"], ["bathrooms", "Too few bathrooms"], ["sqft", "Too small"], ["available_date", "Free too late"], ["pets", "No pets"], ["parking", "No parking"], ["income_restricted", "Has income limits"]]
      .map(([f, words]) => [words, out.filter((x) => x.excluded.includes(f)).length]).filter(([, n]) => n);
    if (why.length) table("Ruled out", why);
    if (out.some((x) => x.excluded.length > 1)) box.append(el("p", "sec-note", "Some miss more than one limit, so these add up to more than the total."));
    const go = el("button", "btn btn-quiet btn-sm", `See all ${out.length.toLocaleString()} that were ruled out`);
    go.type = "button";
    go.addEventListener("click", () => { view.misses = true; mapFitted = false; closePop(); renderHomes(); $("#misses").scrollIntoView({ block: "start", behavior: "smooth" }); });
    if (out.length) box.append(go);
    return box;
  }

  // How far past the limits a home is, so "Raise it a little" homes come first: 0.1 is a tenth over one limit
  function gapOf(item) {
    const s = limits();
    return item.excluded.reduce((sum, field) => {
      if (field === "rent") return sum + Math.abs(item.effective_monthly_cost / (item.effective_monthly_cost > (s.max_rent ?? Infinity) ? s.max_rent : s.min_rent) - 1);
      if (field === "commute") return sum + item.commute.people.filter((p) => p.over_cap).reduce((t, p) => t + p.worst_leg_minutes / p.max_minutes - 1, (item.commute.no_trip_people || []).length * 2);
      if (field === "sqft") return sum + 1 - item.listing.sqft / s.min_sqft;
      return sum + 0.25;
    }, 0);
  }

  const isSaved = (item) => {
    const stage = (item.listing.pipeline || {}).stage;
    return !isDropped(item) && ((item.listing.annotation || {}).status === "shortlist" || stage === "verified" || ACTIVE_STAGES.includes(stage));
  };

  const SORTS = {
    rent: (a, b) => (a.effective_monthly_cost ?? 1e9) - (b.effective_monthly_cost ?? 1e9),
    commute: (a, b) => (worstLeg(a) ?? 999) - (worstLeg(b) ?? 999),
    sqft: (a, b) => (num(b.listing.sqft) ?? -1) - (num(a.listing.sqft) ?? -1),
    newest: (a, b) => freshness(a) - freshness(b),
  };
  const freshness = (item) => ({ new: 0, changed: 1 })[(item.listing.change || {}).kind] ?? 2;

  function renderHomes() {
    const scored = computeHomes();
    renderFilterBar();
    const shown = scored.filter((item) => !isDropped(item) && matchesView(item));
    const sort = SORTS[$("#sort-select").value];
    if (sort) shown.sort(sort);
    const fits = shown.filter((x) => x.passes);
    const maybe = shown.filter(Rank.mightFit);
    const untimed = shown.filter(isUntimed);
    const missed = shown.filter((x) => !x.eligible);
    if (!sort) missed.sort((a, b) => gapOf(a) - gapOf(b) || b.score - a.score);

    $("#count-line").textContent = !scored.length ? "No apartments yet" : fits.length ? `${plural(fits.length, "apartment")} ${view.inMap ? "here " : ""}${fits.length === 1 ? "fits" : "fit"} your limits` : maybe.length ? `${plural(maybe.length, "apartment")} might fit your limits`
      : runActive && untimed.length ? `${plural(untimed.length, "apartment")} so far, commutes still to come` : runActive ? "Nothing that fits so far" : "No apartment fits all your limits";
    const wider = isWider();
    renderPool(scored);
    const early = ((state.status && state.status.stopped_early) || []).map(sourceName);
    $("#found-line").textContent = wider ? "You’ve widened the search, so there may be more apartments out there." : "";
    const readInChrome = ((state.status && state.status.in_chrome) || []).filter((s) => s.on && s.status !== "running");
    const whole = readInChrome.filter((s) => s.all_read && s.homes);
    const reads = [early.length ? `${andWords(early)} had more listings than one search reads, so this isn’t everything there.` : "", ...(whole.length > 1 ? [`Every page read in your Chrome: ${andWords(whole.map((s) => `${s.name} ${s.homes.toLocaleString()}`))} listings.`] : []),
      ...readInChrome.filter((s) => whole.length < 2 || !s.all_read).map((s) => `${s.name}: ${readOf(s)}`)].filter(Boolean);
    $("#top-refresh-btn").hidden = Boolean(demo);
    $("#top-refresh-btn").disabled = runActive;
    $("#saved-count").textContent = String(scored.filter(isSaved).length);

    const note = $("#route-context");
    const noTimetable = ((state.routes && state.routes.warnings) || []).find((w) => /^No public transport was found/.test(w));
    const trouble = state.commuteProblem || (untimed.length && noTimetable) || (!runActive && state.routes && state.routes.status === "stale" && state.routes.message);
    const later = trouble && / still to time\. /.test(trouble); // the day's lookups ran out, which the next search puts right
    note.hidden = !trouble || Boolean(later);
    note.textContent = trouble || "";
    const partial = readInChrome.filter((s) => !s.all_read);
    const gaps = [early.length || partial.length ? `${andWords([...early, ...partial.map((s) => s.name)])} only partly read` : "", later ? "Commute lookups ran out for today" : "", oldExtension ? "Extension needs a reload" : ""].filter(Boolean);
    $("#gaps").hidden = !gaps.length && !reads.length;
    $("#gaps-line").textContent = gaps.length ? gaps.join(" · ") : "What was read in your Chrome";
    $("#early-line").replaceChildren(...[...reads, later ? trouble : "", oldExtension ? RELOAD : ""].filter(Boolean).map((words) => el("span", "read-line", words)));

    // Redrawing replaces the button that was just pressed, so put the keyboard back on its successor
    const held = document.activeElement && document.activeElement.closest(".listing-stack [data-key]");
    const back = held && [held.closest("[data-listing]").dataset.listing, held.dataset.key];
    const main = [...fits, ...maybe, ...untimed];
    const rows = document.createDocumentFragment();
    main.slice(0, rowLimit).forEach((item, i) => {
      if (i === fits.length && maybe.length) rows.append(el("p", "stack-divider", `${plural(maybe.length, "apartment")} might fit. Check what the listing leaves out, or who can rent it`));
      if (i === fits.length + maybe.length) rows.append(el("p", "stack-divider", `${plural(untimed.length, "apartment")} ${untimed.length === 1 ? "fits" : "fit"} your other limits, but the commute isn’t timed yet`));
      rows.append(homeCard(item, { best: !sort && i === 0 && item.passes && !item.approximate }));
    });
    $("#listing-stack").replaceChildren(rows);
    askPhotos(main.slice(0, rowLimit));
    const left = main.length - rowLimit;
    $("#more-rows").hidden = left <= 0;
    $("#more-note").textContent = `Showing ${Math.min(rowLimit, main.length)} of ${main.length.toLocaleString()}`;
    $("#more-btn").textContent = `Show ${Math.min(PAGE, Math.max(left, 0))} more`;
    $("#empty-state").hidden = main.length > 0;
    if (!main.length) renderEmptyState(scored, missed);

    $("#misses").hidden = !missed.length;
    const close = missed.filter(isClose).slice(0, 3);
    $("#misses-title").textContent = view.misses ? `All ${missed.length.toLocaleString()} that were ruled out` : close.length ? "Close calls" : `${plural(missed.length, "apartment")} ruled out`;
    const why = [["rent", "on rent"], ["commute", "on commute"], ["rooms", "on size"], ["available_date", "on move-in date"], ["other", "on something else"]]
      .map(([key, words]) => [missed.filter((x) => x.excluded.some((f) => (key === "rooms" ? ["bedrooms", "bathrooms", "sqft"].includes(f) : key === "other" ? ["pets", "parking", "income_restricted"].includes(f) : f === key))).length, words]).filter(([n]) => n);
    $("#misses-line").textContent = view.misses ? `${why.map(([n, words]) => `${n} ${words}`).join(", ")}.${sort ? "" : " The closest are first."}` : close.length ? "Just past one limit, in case it’s worth bending." : "None of them came close to your limits.";
    $("#misses-btn").textContent = view.misses ? (close.length ? "Show only close calls" : "Hide them") : `See all ${missed.length.toLocaleString()} ruled out`;
    $("#misses-btn").setAttribute("aria-expanded", String(view.misses));
    $("#misses-stack").replaceChildren(...(view.misses ? missed.slice(0, 60) : close).map((item) => homeCard(item, {})));

    askPhotos(view.misses ? missed.slice(0, 60) : close);

    onMap = [...fits, ...maybe, ...(view.misses ? missed.slice(0, 60) : close), ...untimed];
    if (selectedId && !scored.some((x) => x.listing_id === selectedId)) selectedId = null;
    if (back) {
      const again = document.querySelector(`[data-listing="${CSS.escape(back[0])}"] [data-key="${back[1]}"]`);
      if (again) again.focus({ preventScroll: true });
    }
    renderDetail();
    updateMapMarkers();
  }

  let onMap = [];

  // An empty list says which limit is in the way and offers the smallest change that would show something
  function renderEmptyState(scored, missed) {
    const actions = $("#empty-actions");
    const msg = $("#empty-message");
    actions.replaceChildren();
    const button = (label, cls, fn) => {
      const b = el("button", `btn ${cls}`, label);
      b.type = "button";
      b.addEventListener("click", fn);
      actions.append(b);
    };
    if (!scored.length) {
      $("#empty-title").textContent = "No apartments yet";
      msg.textContent = "Say what you need and where everyone works, and Goldblum looks through the rental sites for you.";
      button("Start a search", "btn-ink", openStart);
      return;
    }
    const typed = $("#search-input").value.trim();
    if (!missed.length) {
      $("#empty-title").textContent = "Nothing matches";
      msg.textContent = typed ? `No apartment here mentions “${typed}”.` : "No apartment here matches the extra choices under More.";
      button("Clear them", "btn-ink", () => { $("#search-input").value = ""; view.source = ""; view.known = false; keepToMap(false); renderHomes(); });
      return;
    }
    if (rentUpsideDown()) {
      const each = residentsCount() > 1 ? " each" : "";
      const share = (v) => fmtMoney(v / residentsCount());
      $("#empty-title").textContent = "Your lowest rent is above your highest";
      msg.textContent = `You asked for at least ${share(limits().min_rent)}${each} and at most ${share(limits().max_rent)}${each}, so nothing can fit.`;
      button("Drop the lowest rent", "btn-ink", () => changeLimits({ min_rent: null }));
      return;
    }
    const near = missed.find((x) => x.excluded.length === 1) || missed[0];
    $("#empty-title").textContent = "Loosen one limit";
    msg.textContent = `The closest is ${nameOf(near)}: ${missesOf(near).join(", ")}.`;
    if (near.excluded.length === 1 && near.excluded[0] === "commute") {
      const over = near.commute.people.filter((p) => p.over_cap);
      const names = personNames();
      const to = (p) => Math.ceil(p.worst_leg_minutes / 5) * 5;
      if (over.length) button(`Allow ${over.map((p) => `${names.get(String(p.person_id)) || p.person_id} ${to(p)} min`).join(", ")}`, "btn-ink", () => { over.forEach((p) => { capOverrides[p.person_id] = to(p); }); limitsChanged(); });
    } else if (near.excluded.length === 1 && near.excluded[0] === "rent" && near.effective_monthly_cost > (num(limits().max_rent) ?? Infinity)) {
      const res = residentsCount();
      const each = Math.ceil(near.cost_per_person / 25) * 25;
      button(`Raise rent to ${fmtMoney(each)}${res > 1 ? " each" : ""}`, "btn-ink", () => changeLimits({ max_rent: each * res, budget_per_person: each }));
    }
    if (!view.misses) button("Show the closest apartments", "btn-quiet", () => { view.misses = true; renderHomes(); });
  }

  const factsOf = (l) => [
    num(l.bedrooms) === null ? "Bedrooms not given" : l.bedrooms === 0 ? "Studio" : `${l.bedrooms} bed`,
    num(l.bathrooms) === null ? "baths not given" : `${l.bathrooms} bath`,
    num(l.sqft) === null ? null : `${Math.round(l.sqft).toLocaleString()} sq ft`,
    l.available_date ? (freeNow(l.available_date) ? "free now" : `from ${fmtDate(l.available_date)}`) : null,
  ].filter(Boolean).join(" · ");

  // "transit/walk" is how the way there and the way back were fastest
  function byWords(mode) {
    const said = { transit: "by bus or train", drive: "by car", walk: "on foot", bike: "by bike", mixed: "by different ways" };
    const [there, back] = String(mode).split("/").map((m) => said[m] || `by ${m}`);
    return back && back !== there ? `${there}, ${back} home` : there;
  }

  // Everyone's trip in words. The limit is only said when a trip is close to it or past it.
  function commuteLine(item) {
    if (!people().length) return document.createDocumentFragment();
    const box = el("p", "trips");
    if (!item.commute) {
      box.append(el("span", "trip-none", num(item.listing.lat) === null ? "No address to time a commute from" : "Commute not timed yet"));
      return box;
    }
    const names = personNames();
    item.commute.people.forEach((p) => {
      const worst = num(p.worst_leg_minutes);
      const cap = num(p.max_minutes);
      const band = capBand(worst, cap);
      const trip = el("span", "trip");
      if (band) trip.dataset.band = band;
      trip.append(el("span", "trip-name", `${names.get(String(p.person_id)) || p.person_id} `));
      if (worst === null) trip.append(el("span", "trip-none", p.status === "no_trip" ? "no trip" : "not timed"));
      else trip.append(document.createTextNode(p.rough || item.approximate ? "about " : ""), minutes(shownMinutes(worst, cap)), band === "tight" || band === "over" ? limitWords(cap) : "");
      box.append(trip);
    });
    return box;
  }

  function limitWords(cap) {
    const words = el("span", "trip-limit");
    words.append(el("span", "sep", ", "), document.createTextNode(`limit ${cap}`));
    return words;
  }
  function minutes(n) {
    const b = el("b", "", String(n));
    b.append(el("span", "unit", " min"));
    return b;
  }

  const SAVE_ICON = '<svg viewBox="0 0 12 15" width="12" height="15" aria-hidden="true"><path d="M1.5 1.5h9v12L6 10.2 1.5 13.5z" fill="var(--mark, none)" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"></path></svg>';
  function saveButton(item) {
    const on = isSaved(item);
    const b = el("button", `btn btn-sm btn-save${on ? " is-on" : ""}`);
    b.type = "button";
    b.dataset.key = "save";
    b.innerHTML = SAVE_ICON;
    b.append(el("span", "", on ? "Saved" : "Save"));
    b.setAttribute("aria-pressed", String(on));
    b.setAttribute("aria-label", `${on ? "Remove" : "Save"} ${nameOf(item)}`);
    b.addEventListener("click", async (e) => {
      e.stopPropagation();
      const l = item.listing;
      const stage = (l.pipeline || {}).stage;
      const contacted = ACTIVE_STAGES.includes(stage);
      if (on && contacted) { switchTab("saved"); return; } // there is history on it, so it is put away from the Saved page instead
      try {
        if (on && stage === "verified") await post("/api/pipeline", { id: l.id, stage: "found" });
        marked(l.id, await post("/api/annotation", { id: l.id, status: on ? "none" : "shortlist", note: (l.annotation || {}).note || "" }));
      } catch (err) { setNotice(err.message, "error"); }
    });
    return b;
  }

  // What a month comes to once free months are spread over the lease. Only ever shown beside the real monthly cost, never judged.
  function averagedCost(item) {
    const free = num(item.listing.concession_months), cost = num(item.effective_monthly_cost), lease = num(item.listing.lease_months);
    const term = lease !== null && lease > free ? lease : 12;
    return free && free > 0 && free < term && cost !== null ? cost * (term - free) / term : null;
  }

  function priceLine(item) {
    const box = el("div", "price");
    const res = residentsCount();
    if (item.cost_per_person === null) { box.append(el("b", "", "Rent not given")); return box; }
    box.append(el("b", "", fmtMoney(item.cost_per_person)), document.createTextNode(res > 1 ? " each" : " a month"));
    const months = num(item.listing.concession_months);
    const averaged = averagedCost(item);
    const more = [res > 1 ? `${fmtMoney(item.effective_monthly_cost)} in all` : "", averaged !== null ? `averages ${fmtMoney(averaged / res)}${res > 1 ? " each" : ""} with ${plural(months, "month")} free` : ""].filter(Boolean).join(", ");
    if (more) box.append(el("span", "price-more", more));
    return box;
  }

  const streetOf = (l) => {
    const street = String(l.address || "Address not given").split(",")[0];
    if (!l.unit) return street;
    const bare = street.replace(/\s+(?:#|apt\.?|unit)\s*(\S+)$/i, (all, unit) => (unit.toLowerCase() === String(l.unit).replace(/^(?:#|apt\.?|unit)\s*/i, "").toLowerCase() ? "" : all)); // "12 Oak St #2" with unit 2
    return `${bare}, ${/^(unit|apt|#)/i.test(l.unit) ? "" : "unit "}${l.unit}`;
  };
  const NO_STREET = { unopened: "address not in the search results", no_address: "no street address given" };
  // An ad that gives only an area says so, because its pin and its commutes are then only roughly right
  const whereOf = (item) => (item.approximate ? [String(item.listing.address || "").split(",")[0], NO_STREET[item.approximate]].filter(Boolean).join(", ") : streetOf(item.listing));

  // Who sent back that they like this one, wherever it is advertised
  function fansOf(item) {
    const ids = new Set([item.listing_id, ...(item.also_on || []).map((c) => c.listing_id)]);
    return Object.entries(state.picks || {}).filter(([, likes]) => likes.some((id) => ids.has(id))).map(([name]) => name);
  }
  function fansLine(item) {
    const names = fansOf(item);
    return names.length ? el("p", "home-fans", `Liked by ${names.join(", ")}`) : document.createDocumentFragment();
  }

  // The copy to open: this one, unless it was last seen days ago and another site showed the home more recently
  const daysSince = (l) => (l.observed_at ? (Date.now() - new Date(l.observed_at)) / 864e5 : 0);
  function freshCopy(item) {
    const copies = (item.also_on || []).map((c) => state.listings.find((x) => x.id === c.listing_id)).filter((x) => x && x.url && x.observed_at);
    const best = copies.sort((a, b) => daysSince(a) - daysSince(b))[0];
    return best && daysSince(item.listing) > 1.5 && daysSince(best) < daysSince(item.listing) ? best : item.listing;
  }

  // Every photo of the homes on screen. The list comes with one each; the rest are asked for once, when a home is shown.
  const galleries = new Map();
  let asking = new Set();
  const copiesOf = (item) => [item.listing_id, ...(item.also_on || []).map((c) => String(c.listing_id))];
  const coverOf = (item) => item.listing.photo_url || (item.also_on || []).map((c) => (state.listings.find((x) => x.id === c.listing_id) || {}).photo_url).find(Boolean) || null;
  // The copy with the most photos is shown on its own, because sites resize the same pictures and mixing them would repeat every room
  function photosOf(item) {
    const most = copiesOf(item).map((id) => galleries.get(id) || []).sort((a, b) => b.length - a.length)[0];
    const cover = coverOf(item);
    return most.length ? most : cover ? [cover] : [];
  }
  function askPhotos(items) {
    items.flatMap(copiesOf).forEach((id) => { if (!galleries.has(id)) { galleries.set(id, []); asking.add(id); } });
    if (demo || !asking.size) { asking.clear(); return; }
    const ids = [...asking];
    asking = new Set();
    for (let i = 0; i < ids.length; i += 60) {
      const some = ids.slice(i, i + 60);
      api(`/api/photos?${some.map((id) => `id=${encodeURIComponent(id)}`).join("&")}`).then((found) => {
        Object.entries(found || {}).forEach(([id, urls]) => galleries.set(id, urls));
        if (Object.keys(found || {}).length) document.dispatchEvent(new CustomEvent("photos", { detail: new Set(Object.keys(found)) }));
      }).catch(() => some.forEach((id) => galleries.delete(id))); // asked again the next time they are drawn
    }
  }

  function picture(src, onGone, eager) {
    const img = document.createElement("img");
    Object.assign(img, { src, alt: "", loading: eager ? "eager" : "lazy", decoding: "async", referrerPolicy: "no-referrer" });
    if (onGone) img.addEventListener("error", onGone, { once: true });
    return img;
  }
  // Four sites list their photos small but keep a large copy at a matching address; if that one is missing, the small one stays
  const LARGE = [[/^(https:\/\/content\.domu\.com\/)styles\/\w+\/s3\/(.+)\.webp$/, "$1$2"], [/^(https:\/\/photos\.zillowstatic\.com\/fp\/\w+)-\w+\.(jpg|webp)$/, "$1-cc_ft_1536.jpg"],
    [/^(https:\/\/ssl\.cdn-redfin\.com\/photo\/rent\/[\w-]+)\/islphoto\/genIsl\./, "$1/bigphoto/"],
    [/^(https:\/\/ap\.rdcpix\.com\/.+-)w480_h360(\.\w+)$/, "$1w1280_h960$2"]];
  function largePicture(src, onGone) {
    const large = LARGE.reduce((url, [from, to]) => url.replace(from, to), src);
    if (large === src) return picture(src, onGone, true);
    const img = picture(large, () => { if (onGone) img.addEventListener("error", onGone, { once: true }); img.src = src; }, true);
    return img;
  }
  const ARROW = (d) => `<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="${d}" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"></path></svg>`;
  const PREV = ARROW("M10 3 5 8l5 5"), NEXT = ARROW("m6 3 5 5-5 5");
  function arrow(cls, label, icon, go) {
    const b = el("button", `flip ${cls}`);
    b.type = "button";
    b.innerHTML = icon;
    b.setAttribute("aria-label", label);
    b.addEventListener("click", (e) => { e.stopPropagation(); go(); });
    return b;
  }

  // A home without a photo shows the streets around it, from the same map the page already draws
  function spotOf(item) {
    const lat = num(item.listing.lat), lon = num(item.listing.lon);
    if (demo || lat === null || lon === null || !(mapAllowed || remembers("goldblum-map"))) return [];
    const box = el("span", `photo-spot${item.approximate ? " is-loose" : ""}`);
    const across = 2 ** 15, turn = Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360));
    const x = ((lon + 180) / 360) * across, y = ((1 - turn / Math.PI) / 2) * across;
    for (let tx = Math.floor(x - 0.7); tx <= Math.floor(x + 0.7); tx += 1) {
      for (let ty = Math.floor(y - 0.5); ty <= Math.floor(y + 0.5); ty += 1) {
        const tile = Object.assign(el("img"), { src: `https://tile.openstreetmap.org/15/${tx}/${ty}.png`, alt: "", loading: "lazy" });
        tile.addEventListener("error", () => tile.remove());
        Object.assign(tile.style, { left: `calc(50% + ${Math.round((tx - x) * 256)}px)`, top: `calc(50% + ${Math.round((ty - y) * 256)}px)` });
        box.append(tile);
      }
    }
    return [box];
  }

  // The home's photos, one at a time, or where it is when no site shows one, so a gap never looks like a loading error
  function photoOf(item, cls) {
    const box = el("div", `photo ${cls || ""}`);
    let at = 0;
    const bare = (words) => {
      box.classList.add("is-none");
      const open = freshCopy(item);
      const say = el("span", "photo-none", `${words}${open.url ? ` from ${sourceName(open.source)}. ` : ""}`);
      if (open.url) say.append(Object.assign(el("a", "", "See the listing"), { href: open.url, target: "_blank", rel: "noopener noreferrer" }));
      box.replaceChildren(...spotOf(item), say);
    };
    const draw = () => {
      const all = photosOf(item);
      if (!all.length && item.listing.building_photo) {
        box.replaceChildren(picture(item.listing.building_photo, () => bare("No photo")), el("span", "photo-count", "Same building"));
        return;
      }
      if (!all.length) { bare("No photo"); return; }
      at = (at + all.length) % all.length;
      const parts = [picture(all[at], () => bare("Photo didn’t load"))];
      if (all.length > 1 && cls !== "is-column") {
        const step = (by) => () => { at += by; draw(); };
        parts.push(arrow("is-prev", "Photo before", PREV, step(-1)), arrow("is-next", "Next photo", NEXT, step(1)), el("span", "photo-count", `${at + 1} / ${all.length}`));
        const frames = el("div", "frames");
        all.slice(1, 4).forEach((src) => frames.append(picture(src, (e) => e.target.remove())));
        parts.push(frames);
      }
      box.replaceChildren(...parts);
    };
    draw();
    const ids = copiesOf(item);
    document.addEventListener("photos", function late(e) {
      if (!box.isConnected) { document.removeEventListener("photos", late); return; }
      if (at === 0 && ids.some((id) => e.detail.has(id))) draw();
    });
    return box;
  }

  // An open home's photos: the first one large, four more beside it, and all of them at full size behind a click
  function galleryBox(item) {
    const all = photosOf(item);
    if (!all.length && item.listing.building_photo) return photoOf(item, "is-building");
    const box = el("div", `gallery has-${Math.min(all.length, 5)}`);
    all.slice(0, 9).forEach((src, i) => {
      const b = el("button", "gallery-shot");
      b.type = "button";
      b.setAttribute("aria-label", `Photo ${i + 1} of ${all.length}, full size`);
      b.append((i ? picture : largePicture)(src, () => b.classList.add("is-gone"), i < 5));
      b.addEventListener("click", () => openPhotos(item, i));
      box.append(b);
    });
    if (all.length > 9) {
      const more = el("button", "btn btn-line btn-sm gallery-all", `See all ${all.length} photos`);
      more.type = "button";
      more.addEventListener("click", () => openPhotos(item, 0));
      box.append(more);
    }
    return box;
  }
  function openPhotos(item, start) {
    const all = photosOf(item);
    const box = document.createElement("dialog");
    box.className = "lightbox";
    box.setAttribute("aria-label", `Photos of ${nameOf(item)}`);
    let at = start;
    const stage = el("div", "lightbox-stage");
    const count = el("span", "lightbox-count");
    const strip = el("div", "lightbox-strip");
    const show = (i) => {
      at = (i + all.length) % all.length;
      stage.replaceChildren(largePicture(all[at]));
      count.textContent = `${at + 1} of ${all.length}`;
      [...strip.children].forEach((b, n) => b.setAttribute("aria-current", String(n === at)));
      if (strip.children[at]) strip.children[at].scrollIntoView({ block: "nearest", inline: "center" });
    };
    all.forEach((src, i) => {
      const b = el("button", "lightbox-thumb");
      b.type = "button";
      b.setAttribute("aria-label", `Photo ${i + 1}`);
      b.append(picture(src));
      b.addEventListener("click", () => show(i));
      strip.append(b);
    });
    const close = el("button", "btn btn-quiet btn-sm", "Close");
    close.type = "button";
    close.addEventListener("click", () => box.close());
    const top = el("div", "lightbox-top");
    top.append(el("b", "", nameOf(item)), count, close);
    box.append(top, stage, strip);
    if (all.length > 1) box.append(arrow("is-prev", "Photo before", PREV, () => show(at - 1)), arrow("is-next", "Next photo", NEXT, () => show(at + 1)));
    box.addEventListener("keydown", (e) => { if (e.key === "ArrowLeft") show(at - 1); if (e.key === "ArrowRight") show(at + 1); });
    stage.addEventListener("click", (e) => { if (e.target === stage) box.close(); });
    let from = null; // a finger drawn sideways turns the photo
    stage.addEventListener("touchstart", (e) => { from = e.touches.length === 1 ? e.touches[0] : null; }, { passive: true });
    stage.addEventListener("touchend", (e) => {
      if (!from || all.length < 2) return;
      const { clientX, clientY } = e.changedTouches[0], x = clientX - from.clientX, y = clientY - from.clientY;
      if (Math.abs(x) > 40 && Math.abs(x) > Math.abs(y) * 1.5) show(at + (x < 0 ? 1 : -1));
    }, { passive: true });
    box.addEventListener("close", () => box.remove());
    document.body.append(box);
    box.showModal();
    show(start);
  }

  const sitesOf = (item) => [...new Set([item.listing.source, ...item.also_on.map((c) => c.source)].map(sourceName))];

  function homeCard(item, { best }) {
    const l = item.listing;
    const [name, hood] = namesOf(l);
    const where = l.title && [hood, whereOf(item)].filter(Boolean).join(", ");
    const same = where && (where === name || where.startsWith(`${name}, unit `)); // the title is only the address
    const card = el("article", `home${item.eligible ? "" : " is-miss"}`);
    card.dataset.listing = item.listing_id;
    card.classList.toggle("is-selected", item.listing_id === selectedId);
    const main = el("div", "home-main");
    const title = el("h3", "home-name");
    const open = el("button", "home-open", same ? where : name);
    open.type = "button";
    open.dataset.key = "open";
    title.append(open);
    if (best) { card.classList.add("is-best"); title.append(el("span", "home-best", "Best match")); }
    card.classList.toggle("is-saved", isSaved(item));
    main.append(priceLine(item), title, el("p", "home-where", where && !same ? where : `On ${andWords(sitesOf(item))}`), el("p", "home-facts", factsOf(l)));
    if (noteOf(item)) main.append(noteLine(item));
    else if (item.price_flag) main.append(el("p", "home-note is-tight", item.price_flag.short));
    else if (item.flags.length) main.append(el("p", "home-note is-tight", item.flags.join(", ")));
    else if (unsaid(item).some((word) => word !== "rent")) main.append(el("p", "home-note", `Doesn’t give the ${listWords(unsaid(item).filter((word) => word !== "rent"))}`)); // the price line says that one
    main.append(fansLine(item));
    main.insertBefore(commuteLine(item), main.querySelector(".home-note"));
    card.append(photoOf(item), main, saveButton(item));
    card.addEventListener("click", (e) => { if (!e.target.closest("a, button:not(.home-open)")) openDetail(item.listing_id); });
    card.addEventListener("pointerenter", () => pinHover(item.listing_id, true));
    card.addEventListener("pointerleave", () => pinHover(item.listing_id, false));
    return card;
  }

  document.addEventListener("photos", (e) => { if (selectedId && computeHomes().some((x) => x.listing_id === selectedId && copiesOf(x).some((id) => e.detail.has(id)))) renderDetail(); });

  const andWords = (words) => (words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`);
  const listWords = (words) => (words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} or ${words[words.length - 1]}`);

  // ------------------------------------------------------------------ Homes: one home in full, over the map
  let selectedId = null;
  function openDetail(id) {
    // From one apartment to the next is one step, so Back goes to the list and not through each of them
    if (selectedId && activeTab === "homes") visitStep({ tab: "homes", id, over: (history.state || {}).over }, "replaceState");
    else visitStep({ tab: "homes", id, over: activeTab }, "pushState");
    showDetail(id);
  }
  function showDetail(id) {
    selectedId = id;
    if (activeTab !== "homes") switchTab("homes", { step: null });
    markSelected();
    renderDetail(true);
    updateMapMarkers();
    const at = $("#detail");
    at.scrollTop = 0;
    at.focus({ preventScroll: true });
  }
  function closeDetail() {
    if ((history.state || {}).over === "homes") { history.back(); return; } // the list is the step before
    visitStep({ tab: "homes", id: null }, "replaceState");
    hideDetail();
  }
  function hideDetail() {
    const was = selectedId;
    selectedId = null;
    markSelected();
    renderDetail();
    updateMapMarkers();
    const card = was && document.querySelector(`[data-listing="${CSS.escape(was)}"] .home-open`);
    if (card) card.focus({ preventScroll: true });
  }
  function markSelected() {
    $$(".home").forEach((c) => c.classList.toggle("is-selected", c.dataset.listing === selectedId));
  }

  function renderDetail() {
    const box = $("#detail");
    const item = selectedId && computeHomes().find((x) => x.listing_id === selectedId);
    box.hidden = !item;
    document.body.classList.toggle("has-detail", Boolean(item));
    if (!item) return;
    const l = item.listing;
    const res = residentsCount();
    const [name, hood] = namesOf(l);
    const top = box.scrollTop;
    box.replaceChildren();

    const bar = el("div", "detail-bar");
    const back = el("button", "text-btn is-link", window.matchMedia("(max-width: 960px)").matches && !document.body.classList.contains("is-map") ? "Back to the list" : "Back to the map");
    back.type = "button";
    back.addEventListener("click", closeDetail);
    const actions = el("span", "detail-actions");
    if (!isDropped(item)) {
      const no = el("button", "btn btn-sm", "Not for us");
      no.type = "button";
      no.addEventListener("click", async () => {
        const before = (l.pipeline || {}).stage || "found";
        closeDetail();
        if (await updateHome(item.listing_id, { stage: "dropped" })) offerUndo(`${nameOf(item)} is off your list.`, () => updateHome(item.listing_id, { stage: before }));
      });
      actions.append(no);
    }
    actions.append(saveButton(item));
    bar.append(back, actions);

    askPhotos([item]);
    const gallery = galleryBox(item);
    const head = el("header", "detail-head");
    head.append(el("h2", "", hood ? `${name}, ${hood}` : name));
    const where = !l.title ? String(l.address || "").split(",").slice(1).join(",").trim() : [l.address, l.unit ? `Unit ${String(l.unit).replace(/^(unit|apt\.?|#)\s*/i, "")}` : null].filter(Boolean).join(", ");
    if (where) head.append(el("p", "detail-where", where));
    const misses = missesOf(item);
    if (misses.length) head.append(el("p", "home-note is-over", misses.join(", ")));

    const facts = (rows, cls) => {
      const dl = el("dl", cls || "facts");
      rows.filter(Boolean).forEach(([k, v, tone]) => { const row = el("div"); row.append(el("dt", "", k), el("dd", tone || "", v)); dl.append(row); });
      return dl;
    };
    // What it costs and where to see it stay in view beside the rest
    const side = el("aside", "detail-side");
    side.setAttribute("aria-label", "Rent and links");
    const months = num(l.concession_months);
    const fees = num(l.monthly_fees);
    const budget = budgetEach();
    side.append(priceLine(item));
    const open = freshCopy(item);
    if (open.url) {
      const go = el("a", "btn btn-ink", `See it on ${sourceName(open.source)}`);
      Object.assign(go, { href: open.url, target: "_blank", rel: "noopener noreferrer" });
      side.append(go);
      if (daysSince(open) > 1.5) side.append(el("p", "sec-note", `Last seen there ${fmtDate(open.observed_at)}, so it may be gone. Search again to check.`));
    } else side.append(el("p", "sec-note", l.synthetic ? "An invented apartment, so there is no listing to open." : `Listed on ${sourceName(l.source)}.`));
    const rent = item.effective_monthly_cost === null ? el("p", "sec-note", "The listing doesn’t give the rent.") : facts([
      ["Advertised", `${fmtMoney(l.rent)} a month`],
      ["Monthly fees", fees ? `+ ${fmtMoney(fees)}` : fees === 0 ? "None" : "Not given"],
      fees ? ["You pay", `${fmtMoney(item.effective_monthly_cost)} a month`] : null,
      res > 1 ? [`Split ${res} ways`, `${fmtMoney(item.cost_per_person)} each`] : null,
      budget !== null ? [item.cost_per_person > budget ? "Over your limit by" : "Under your limit by", `${fmtMoney(Math.abs(budget - item.cost_per_person))}${res > 1 ? " each" : ""}`, item.cost_per_person > budget ? "is-over" : ""] : null,
      months ? ["Free months", l.concession_text || plural(months, "month")] : null,
      averagedCost(item) !== null ? ["Average with those", `${fmtMoney(averagedCost(item))} a month${res > 1 ? `, ${fmtMoney(averagedCost(item) / res)} each` : ""}`] : null,
      num(l.one_time_fees) ? ["To move in", `${fmtMoney(l.one_time_fees)} in fees, once`] : null,
    ]);
    side.append(rent, alsoOn(item, open));

    const main = el("div", "detail-main");
    const body = el("div", "detail-body");
    body.append(head, side, main);
    box.append(bar, gallery, body);

    const section = (title, ...nodes) => {
      const s = el("section", "detail-sec");
      s.append(...(title ? [el("h3", "", title)] : []), ...nodes.filter(Boolean));
      main.append(s);
    };
    const yes = (v, a, b) => (v === true ? a : v === false ? b : "Not given");
    section("", facts([
      ["Bedrooms", num(l.bedrooms) === 0 ? "Studio" : num(l.bedrooms) ?? "Not given"],
      ["Bathrooms", num(l.bathrooms) ?? "Not given"],
      ["Size", num(l.sqft) === null ? "Not given" : `${Math.round(l.sqft).toLocaleString()} sq ft`],
      ["Free from", l.available_date ? (freeNow(l.available_date) ? "Now" : fmtDate(l.available_date)) : "Not given"],
      ["Pets", yes(l.pets, "Allowed", "Not allowed")],
      ["Parking", yes(l.parking, "Yes", "No")],
    ], "fact-grid"), (l.amenities || []).length ? el("p", "sec-note", l.amenities.join(", ")) : null);

    if (item.commute && item.commute.people.length) {
      const names = personNames();
      const table = el("table", "commute-table");
      table.innerHTML = "<thead><tr><th>Who</th><th>There</th><th>Back</th><th>Bad day</th><th>Limit</th></tr></thead>";
      const rows = el("tbody");
      item.commute.people.forEach((p) => {
        const d = (p.destinations || [])[0] || {};
        const min = (v) => (num(v) === null ? "—" : `${shownMinutes(num(v), num(p.max_minutes))}`);
        const tr = el("tr");
        const who = el("td");
        who.append(el("b", "", names.get(String(p.person_id)) || p.person_id), el("span", "cell-sub", p.best_mode ? byWords(p.best_mode) : p.status === "no_trip" ? "no trip found" : "not timed"));
        const cls = (v) => ({ over: "is-over", tight: "is-tight" })[capBand(num(v), num(p.max_minutes))] || "";
        const bad = Math.max(num(d.outbound_bad_day_minutes) ?? 0, num(d.return_bad_day_minutes) ?? 0) || null;
        tr.append(who, el("td", cls(d.outbound_minutes), min(d.outbound_minutes)), el("td", cls(d.return_minutes), min(d.return_minutes)), el("td", cls(bad), min(bad)), el("td", "", min(p.max_minutes)));
        rows.append(tr);
      });
      table.append(rows);
      section("Commutes, in minutes", table, el("p", "sec-note", "Door to door from published timetables. A bad day is the slowest trip around your usual time, such as when you just miss the bus."),
        item.approximate ? el("p", "home-note is-tight", {
          unopened: "Approximate. The search results don’t show a street address, so these start from a map pin that may only mark the neighborhood. The listing itself may give the address.",
          no_address: "Approximate. The listing gives no street address, so these start from its map pin, which may only mark the neighborhood. Ask for the address.",
          loose_pin: "Approximate. The listing’s map pin is only near its address.",
        }[item.approximate]) : null);
    }

    const ask = [...item.flags, item.price_flag ? item.price_flag.note : null].filter(Boolean);
    const unknown = unsaid(item);
    if (unknown.length) ask.push(`Ask about the ${listWords(unknown).replace(/ or ([^,]*)$/, " and $1")}. The listing doesn’t say.`);
    if (ask.length) {
      const ul = el("ul", "plain-list");
      ask.forEach((t) => ul.append(el("li", "", t)));
      section("Check before you go", ul);
    }
    if (item.beaten_by) {
      const line = el("p", "", `${item.beaten_by.sentence} `);
      const go = el("button", "text-btn is-link", "Show that one");
      go.type = "button";
      go.addEventListener("click", () => openDetail(String(item.beaten_by.listing_id)));
      line.append(go);
      section("There’s a better one", line);
    }
    const spot = spotMap(item);
    if (spot) section("Where it is", spot);
    box.scrollTop = top;
  }

  // The same home on other sites, one line a site, each with its own rent
  function alsoOn(item, open) {
    const lead = { listing_id: item.listing.id, source: item.listing.source, url: item.listing.url, rent: item.listing.rent };
    const page = (c) => (c.url ? String(c.url).split("?")[0] : c.listing_id);
    const sites = new Map(), pages = new Set([page({ ...open, listing_id: open.id })]); // one listing read in two ways is one link
    [lead, ...item.also_on].filter((c) => c.listing_id !== open.id && !pages.has(page(c)) && pages.add(page(c)))
      .forEach((c) => { const name = sourceName(c.source); sites.set(name, [...(sites.get(name) || []), c]); });
    if (!sites.size) return document.createDocumentFragment();
    const box = el("div", "card-also");
    box.append(el("h3", "", "Also on"));
    const list = el("ul");
    const link = (copy, text) => {
      const a = el(copy.url ? "a" : "span", "", text);
      if (copy.url) Object.assign(a, { href: copy.url, target: "_blank", rel: "noopener noreferrer" });
      return a;
    };
    sites.forEach((copies, site) => {
      const row = el("li");
      const names = el("span");
      const name = site === sourceName(open.source) ? `${site} again` : site;
      if (copies.length === 1) names.append(link(copies[0], name));
      else names.append(name, ...copies.slice(0, 5).flatMap((c, i) => [i ? " " : ": ", link(c, String(i + 1))]));
      const rents = copies.map((c) => num(c.rent) ?? num(c.effective_monthly_cost)).filter((r) => r !== null);
      const low = Math.min(...rents), high = Math.max(...rents);
      row.append(names, el("span", "", !rents.length ? "" : low === high ? fmtMoney(low) : `${fmtMoney(low)} to ${fmtMoney(high)}`));
      list.append(row);
    });
    box.append(list);
    return box;
  }

  // The open home covers the big map, so it carries a small one: this home and everyone's work
  let spot = null;
  function spotMap(item) {
    const at = [num(item.listing.lat), num(item.listing.lon)];
    if (!mapReady || !window.L || at.includes(null)) return null;
    if (!spot) {
      const holder = el("div", "spot-map");
      spot = { holder, map: null, layer: null, key: "" };
    }
    requestAnimationFrame(() => {
      if (!spot.holder.isConnected || !spot.holder.offsetWidth) return;
      if (!spot.map) {
        spot.map = window.L.map(spot.holder, { zoomControl: false, scrollWheelZoom: false, preferCanvas: true });
        baseTiles(spot.map);
        spot.layer = window.L.layerGroup().addTo(spot.map);
        addSpecks(spot.map);
      }
      spot.map.invalidateSize({ pan: false });
      const work = people().flatMap((p) => (p.destinations || []).filter((d) => num(d.lat) !== null && num(d.lon) !== null).map((d) => [p.name || p.id, [d.lat, d.lon]]));
      const key = JSON.stringify([at, work]);
      if (key === spot.key) return;
      spot.key = key;
      spot.layer.clearLayers();
      const mark = (point, cls, words) => spot.layer.addLayer(window.L.marker(point, { interactive: false, keyboard: false, icon: window.L.divIcon({ className: cls, iconSize: null, html: el("span", "", words) }) }));
      work.forEach(([who, point]) => mark(point, "work-pin", `${who}’s work`));
      mark(at, "price-pin is-selected", item.cost_per_person === null ? "Here" : fmtMoney(item.cost_per_person));
      spot.map.fitBounds(window.L.latLngBounds([at, ...work.map(([, point]) => point)]), { padding: [44, 30], maxZoom: 15, animate: false });
    });
    return spot.holder;
  }

  // ------------------------------------------------------------------ Homes: the map
  const pins = new Map();
  let mapAllowed = false;
  const remembers = (key, value) => { try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch (_) { /* private window */ } return null; };

  function ensureMap() {
    const invented = state.listings.length > 0 && state.listings.every((l) => l.synthetic === true);
    const ask = !mapReady && !demo && !invented && !mapAllowed && !remembers("goldblum-map");
    $("#map-gate").hidden = !ask;
    if (ask || !$("#side-pane").offsetParent) return; // hidden on a phone until it is asked for
    initLeaflet();
    updateMapMarkers();
  }

  function baseTiles(map) {
    if (demo && demo.basemap(map)) return;
    window.L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> contributors',
      maxZoom: 19,
    }).addTo(map);
  }

  function initLeaflet() {
    if (mapReady || !window.L) return;
    const center = state.config.center || [41.8781, -87.6298];
    leafletMap = window.L.map("listing-map", { zoomControl: false, preferCanvas: true }).setView(center, 12);
    window.L.control.zoom({ position: "topright" }).addTo(leafletMap);
    baseTiles(leafletMap);
    leafletMap.createPane("zone").style.zIndex = 350; // over the map, under the homes
    markerLayer = window.L.layerGroup().addTo(leafletMap);
    leafletMap.on("zoomend", spreadPins);
    leafletMap.on("moveend", () => { if (view.inMap) renderHomes(); });
    $("#in-map").hidden = false;
    landmarkLayer = window.L.layerGroup().addTo(leafletMap);
    mapReady = true;
    specks = addSpecks(leafletMap);
    $("#map-tools").hidden = !people().length;
    if (demo && people().length > 1 && !$("#zone-select").value) { $("#zone-select").value = "all"; switchZone(); }
  }

  const onScreen = (l) => num(l.lat) !== null && num(l.lon) !== null && (!mapReady || leafletMap.getBounds().contains([l.lat, l.lon]));
  function keepToMap(on) {
    view.inMap = on;
    $("#in-map-check").checked = on;
  }

  // Every listing in the city as one speck, under the prices: pale where a limit rules it out, dark where it could still fit
  let specks = null;
  function drawSpecks(map, layer) {
    const size = map.getSize(), pad = 200, ratio = window.devicePixelRatio || 1;
    const canvas = layer.canvas;
    canvas.width = (size.x + pad * 2) * ratio;
    canvas.height = (size.y + pad * 2) * ratio;
    canvas.style.width = `${size.x + pad * 2}px`;
    canvas.style.height = `${size.y + pad * 2}px`;
    window.L.DomUtil.setPosition(canvas, map.containerPointToLayerPoint([-pad, -pad]));
    const pen = canvas.getContext("2d");
    pen.scale(ratio, ratio);
    const r = { 9: 0.6, 10: 0.7, 11: 0.85, 12: 1.15, 13: 1.6, 14: 2.2, 15: 3 }[Math.round(map.getZoom())] || (map.getZoom() > 15 ? 4 : 0.5);
    const homes = computeHomes().filter((x) => !isDropped(x) && num(x.listing.lat) !== null && num(x.listing.lon) !== null);
    [["#adada4", (x) => !x.eligible], ["#4b4b47", (x) => x.eligible]].forEach(([color, test]) => {
      pen.fillStyle = color;
      pen.beginPath();
      homes.forEach((x) => {
        if (!test(x)) return;
        const p = map.latLngToContainerPoint([x.listing.lat, x.listing.lon]);
        if (p.x < -pad || p.y < -pad || p.x > size.x + pad || p.y > size.y + pad) return;
        pen.moveTo(p.x + pad + r, p.y + pad);
        pen.arc(p.x + pad, p.y + pad, r, 0, 6.3);
      });
      pen.fill();
    });
  }
  function addSpecks(map) {
    const layer = { canvas: document.createElement("canvas") };
    map.createPane("specks").style.zIndex = 340;
    map.getPane("specks").append(layer.canvas);
    layer.draw = () => drawSpecks(map, layer);
    map.on("moveend zoomend resize", layer.draw);
    return layer;
  }

  // Dots are drawn on one canvas, because a whole city is thousands of them
  const dotStyle = (item, on) => {
    const color = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return { radius: on ? 7 : item.passes ? 4 : 3, weight: 1, color: color("--bg"), fillColor: item.eligible ? color("--ink-2") : color("--g8"), fillOpacity: 1 };
  };

  function pinHover(id, on) {
    const pin = pins.get(id);
    if (pin && pin.dotOf) { pin.setStyle(dotStyle(pin.dotOf, on)); if (on) pin.bringToFront(); return; }
    if (!pin || !pin.getElement()) return;
    pin.getElement().classList.toggle("is-hover", on);
    pin.setZIndexOffset(on || id === selectedId ? 1000 : 0);
  }

  // Homes on the same block would hide each other's price: a label moves up or down a little, and past that it is a dot until you zoom in
  function spreadPins() {
    const taken = [];
    landmarkLayer.eachLayer((m) => { const at = leafletMap.latLngToLayerPoint(m.getLatLng()); taken.push([at.x, at.y, 64]); });
    const hits = (x, y, w) => taken.some(([a, b, c]) => Math.abs(a - x) < (w + c) / 2 && Math.abs(b - y) < 25);
    pins.forEach((pin) => {
      const label = pin.getElement() && pin.getElement().firstChild;
      if (!label || !label.textContent) return;
      pin.getElement().classList.remove("is-tight");
      const { x, y } = leafletMap.latLngToLayerPoint(pin.getLatLng());
      const w = label.offsetWidth || 56;
      const free = [0, -25, 25].find((dy) => !hits(x, y + dy, w));
      label.style.translate = `0 ${free || 0}px`;
      pin.getElement().classList.toggle("is-tight", free === undefined);
      if (free !== undefined) taken.push([x, y + free, w]);
    });
  }

  // A price on every home in the list; past the first 60 a dot, so a full search stays readable
  function updateMapMarkers() {
    if (!mapReady || !leafletMap) return;
    markerLayer.clearLayers();
    landmarkLayer.clearLayers();
    pins.clear();
    const placed = onMap.filter((x) => num(x.listing.lat) !== null && num(x.listing.lon) !== null);
    const picked = selectedId && !placed.some((x) => x.listing_id === selectedId) ? computeHomes().filter((x) => x.listing_id === selectedId && num(x.listing.lat) !== null) : [];
    [...placed, ...picked].forEach((item, i) => {
      const at = [num(item.listing.lat), num(item.listing.lon)];
      const dot = item.cost_per_person === null || (i >= 60 && item.listing_id !== selectedId);
      const icon = dot ? null : window.L.divIcon({ className: `price-pin${item.eligible ? "" : " is-miss"}${item.listing_id === selectedId ? " is-selected" : ""}`, iconSize: null, html: `<span>${fmtMoney(item.cost_per_person)}</span>` });
      const pin = dot ? window.L.circleMarker(at, dotStyle(item)) : window.L.marker(at, { icon, keyboard: false, title: nameOf(item), zIndexOffset: item.listing_id === selectedId ? 1000 : item.eligible ? 100 : 0 });
      if (dot) pin.dotOf = item;
      pin.on("click", () => {
        openDetail(item.listing_id);
        const card = document.querySelector(`.home[data-listing="${CSS.escape(item.listing_id)}"]`);
        if (card) card.scrollIntoView({ block: "nearest" });
      });
      markerLayer.addLayer(pin);
      pins.set(item.listing_id, pin);
    });
    const missing = computeHomes().filter((x) => num(x.listing.lat) === null && x.listing.address).length;
    $("#locate-listings-btn").hidden = !missing || Boolean(demo);
    if ($("#zone-select").value) {
      people().forEach((p) => (p.destinations || []).forEach((d) => {
        if (num(d.lat) === null || num(d.lon) === null) return;
        const tag = el("span", "", `${p.name || p.id}’s work`);
        landmarkLayer.addLayer(window.L.marker([d.lat, d.lon], { zIndexOffset: 500, icon: window.L.divIcon({ className: "work-pin", iconSize: null, html: tag }), interactive: false, keyboard: false }));
      }));
    }
    drawZone();
    if (!mapFitted) fitMap();
    if (specks) specks.draw();
    spreadPins();
  }

  // Every home on the map, every workplace and the whole shaded area, whatever the size of the pane
  function fitMap() {
    leafletMap.invalidateSize({ pan: false });
    const size = leafletMap.getSize();
    if (!size.x || !size.y) return;
    // Frame the homes that fit; one far-off maybe should not shrink them all into a corner
    const fit = onMap.filter((x) => x.passes && pins.has(x.listing_id));
    let homes = (fit.length > 4 ? fit.map((x) => pins.get(x.listing_id)) : [...pins.values()]).map((pin) => pin.getLatLng());
    if (!homes.length) return;
    // One address placed in the wrong state must not zoom the map out to the whole country
    const middle = (key) => homes.map((at) => at[key]).sort((a, b) => a - b)[Math.floor(homes.length / 2)];
    const center = window.L.latLng(middle("lat"), middle("lng"));
    homes = homes.filter((at) => center.distanceTo(at) < 80000);
    const bounds = window.L.latLngBounds(homes);
    people().forEach((p) => (p.destinations || []).forEach((d) => { if (num(d.lat) !== null && num(d.lon) !== null) bounds.extend([d.lat, d.lon]); }));
    if (zone && zone.overlay && zone.bounds) bounds.extend(zone.bounds);
    // The shading box sits over the top left corner, and prices stick out past the homes they mark
    const top = $("#map-tools").hidden ? 40 : Math.min($("#map-tools").offsetHeight + 40, size.y / 3);
    leafletMap.fitBounds(bounds, { paddingTopLeft: [40, top], paddingBottomRight: [40, 30], maxZoom: 14, animate: false });
    mapFitted = true;
    mapMoved = false;
  }

  function watchMapSize() {
    const box = $("#listing-map");
    ["pointerdown", "wheel", "keydown"].forEach((type) => box.addEventListener(type, () => { mapMoved = true; }, { passive: true }));
    new ResizeObserver(() => {
      if (!box.offsetWidth || !box.offsetHeight) return;
      if (!mapReady) { if (state.listings.length) ensureMap(); return; }
      if (mapMoved) { leafletMap.invalidateSize(); return; }
      fitMap();
      spreadPins();
    }).observe(box);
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
    const box = { top: grid.rows, bottom: -1, left: grid.cols, right: -1 };
    for (let i = 0; i < mix.longest.length; i += 1) {
      if (!inside(i)) continue;
      const row = Math.floor(i / grid.cols);
      const col = i % grid.cols;
      box.top = Math.min(box.top, row);
      box.bottom = Math.max(box.bottom, row);
      box.left = Math.min(box.left, col);
      box.right = Math.max(box.right, col);
      const edge = !inside(i - 1) || !inside(i + 1) || !inside(i - grid.cols) || !inside(i + grid.cols);
      image.data.set([29, 74, 158, edge ? 190 : 62], i * 4);
    }
    canvas.getContext("2d").putImageData(image, 0, 0);
    zone.overlay = window.L.imageOverlay(canvas.toDataURL(), [[grid.south, grid.west], [grid.north, grid.east]], { pane: "zone", interactive: false }).addTo(leafletMap);
    zone.bounds = mix.inside ? [[grid.latAt(box.bottom), grid.lonAt(box.left)], [grid.latAt(box.top), grid.lonAt(box.right)]] : null;
    const lost = who === "all" ? zone.people.filter((p) => !p.stops.length).map((p) => p.name) : [];
    const cut = people.filter((p, i) => caps[i] > p.max_minutes).map((p) => `${p.name}’s is drawn to ${p.max_minutes} min`);
    note.textContent = [
      !mix.inside ? "Nowhere fits. Try a longer commute." : who === "all" ? "Anywhere blue works for everyone, give or take a few minutes." : `Anywhere blue works for ${people[0].name}, give or take a few minutes.`,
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
    select.replaceChildren(option("", "Off"), ...(people.length > 1 ? [option("all", "Everyone")] : []), ...people.map((p) => option(String(p.id), p.name || p.id)));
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
        updateMapMarkers();
        $("#zone-note").textContent = `The commute area could not be drawn: ${err.message}`;
        return;
      } finally { $("#zone-select").disabled = false; }
    }
    if ($("#zone-select").value) mapFitted = false; // new shading comes into view whole; switching it off moves nothing
    updateMapMarkers();
  }

  // ------------------------------------------------------------------ Compare Tab
  function renderCompare() {
    const wrap = $("#compare-wrap");
    const scored = computeHomes();
    const byId = new Map(scored.map((s) => [s.listing.id, s]));
    const items = compareIds.map((id) => byId.get(id)).filter(Boolean);

    if (!items.length) {
      wrap.innerHTML = '<div class="empty-box"><h3>Nothing to compare yet</h3><p>Save a few apartments, then tick Compare on up to four of them on the Saved page.</p></div>';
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
    const corner = el("th", "compare-corner", "");
    hr.append(corner);
    items.forEach((it) => {
      const th = el("th");
      const [name, hood] = namesOf(it.listing);
      const titleLine = el("span", "compare-col-title");
      titleLine.append(el("span", "compare-col-name", name));
      th.append(photoOf(it, "is-column"), titleLine, el("span", "compare-col-meta", hood || ""));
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

    addSection("Rent and space", budgetPP !== null ? `Your limit is ${fmtMoney(budgetPP)} each` : null);
    addRow("Rent each", (i) => {
      const frag = document.createDocumentFragment();
      if (i.cost_per_person === null) return lines("Unknown", null, "cell-quiet");
      const main = el("span", "cell-figure", fmtMoney(i.cost_per_person));
      const gap = budgetPP === null ? null : Math.round(budgetPP - i.cost_per_person);
      frag.append(lines(main, `${fmtMoney(i.effective_monthly_cost)} a month in all`));
      if (gap !== null) frag.append(el("span", `cell-sub${gap < 0 ? " is-over" : ""}`, gap === 0 ? "right at your limit" : `${fmtMoney(Math.abs(gap))} ${gap < 0 ? "over" : "under"} your limit`));
      return frag;
    }, { best: best(items.map((i) => i.cost_per_person), "min"), note: "Lowest", labelSub: "with monthly fees" });
    if (hourValue() !== null) {
      addRow("With commuting time", (i) => (i.true_monthly_cost === null ? lines("Unknown", null, "cell-quiet") : lines(el("span", "cell-figure", `${fmtMoney(i.true_monthly_cost)}/mo`))),
        { best: best(items.map((i) => i.true_monthly_cost), "min"), note: "Lowest", labelSub: `an hour at ${fmtMoney(hourValue())}` });
    }
    addRow("Free months and fees", (i) => {
      const parts = [];
      if (i.listing.concession_text) parts.push(i.listing.concession_text);
      if (num(i.listing.monthly_fees)) parts.push(`${fmtMoney(i.listing.monthly_fees)}/mo fees`);
      if (num(i.listing.one_time_fees)) parts.push(`${fmtMoney(i.listing.one_time_fees)} to move in`);
      return lines(parts.join(" · ") || "None stated", null, parts.length ? "" : "cell-quiet");
    });
    addRow("Rooms", (i) => lines(el("span", "cell-figure", `${i.listing.bedrooms ?? "?"} bed, ${i.listing.bathrooms ?? "?"} bath`)), { best: best(items.map((i) => num(i.listing.bathrooms)), "max"), note: "Most baths" });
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
      addSection("Commutes", "The longer of the trip there and back.");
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
          const worst = shownMinutes(num(pr.worst_leg_minutes), cap);
          const band = capBand(num(pr.worst_leg_minutes), cap);
          const frag = document.createDocumentFragment();
          const main = el("span", "commute-cell");
          main.dataset.band = band || "under";
          main.append(el("span", "cell-figure", `${pr.rough || it.approximate ? "about " : ""}${worst}`), el("span", "commute-cell-mode", band === "tight" || band === "over" ? ` min, limit ${cap}` : " min"));
          frag.append(lines(main));
          const sub = [pr.best_mode ? byWords(pr.best_mode).replace(/^./, (c) => c.toUpperCase()) : null, num(pr.bad_day_leg_minutes) !== null && Math.round(pr.bad_day_leg_minutes) > worst ? `${Math.round(pr.bad_day_leg_minutes)} on a bad day` : null].filter(Boolean).join(" · ");
          if (sub) frag.append(el("span", "cell-sub", sub));
          return frag;
        }, { best: best(legs.map((pr) => (pr ? num(pr.worst_leg_minutes) : null)), "min"), note: "Shortest" });
      });
    }

    if (items.some((i) => i.commute_hours_month !== null)) {
      addRow("All together", (i) => (i.commute_hours_month === null ? lines("Not timed", null, "cell-quiet") : lines(el("span", "cell-figure", `${Math.round(i.commute_hours_month)} hours a month`))),
        { best: best(items.map((i) => i.commute_hours_month), "min"), note: "Least" });
    }

    addSection("Decision");
    addRow("In its favor", (i) => {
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

  // ------------------------------------------------------------------ Saved: every home you're considering, grouped by where it stands
  const GROUPS = [
    ["To contact", ["found", "verified"]],
    ["Waiting to hear back", ["contacted", "replied"]],
    ["Tours", ["tour_booked", "toured"]],
    ["Applied", ["applied", "signed"]],
  ];
  const STAGE_CHOICES = [["verified", "Not contacted yet"], ["contacted", "Contacted"], ["replied", "They replied"], ["tour_booked", "Tour booked"], ["toured", "Toured"], ["applied", "Applied"], ["signed", "Signed"], ["dropped", "Not for us"]];
  let editing = null;
  const drafts = new Map(); // notes typed and not saved yet, which the page must not lose when it redraws

  async function updateHome(id, changes) {
    try {
      marked(id, await post("/api/pipeline", { id, ...changes }));
      return true;
    } catch (err) { setNotice(err.message, "error"); return false; }
  }

  function savedRow(item) {
    const l = item.listing;
    const pipe = l.pipeline || {};
    const note = (l.annotation || {}).note || "";
    const [name, hood] = namesOf(l);
    const row = el("article", "saved");
    row.dataset.saved = item.listing_id;

    const main = el("div", "home-main");
    const title = el("h3", "home-name");
    const open = el("button", "home-open", name);
    open.type = "button";
    open.addEventListener("click", () => openDetail(item.listing_id));
    title.append(open);
    if (hood) title.append(el("span", "hood", hood));
    main.append(priceLine(item), title, el("p", "home-facts", factsOf(l)));
    if (noteOf(item)) main.append(noteLine(item));

    const status = el("div", "saved-status");
    const pick = el("select", "stage-select");
    pick.setAttribute("aria-label", `Where ${name} stands`);
    STAGE_CHOICES.forEach(([v, text]) => { const o = el("option", "", text); o.value = v; pick.append(o); });
    pick.value = pipe.stage === "found" || !pipe.stage ? "verified" : pipe.stage;
    pick.addEventListener("change", () => updateHome(item.listing_id, { stage: pick.value }));
    status.append(pick);
    const cmp = el("label", "check");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = compareIds.includes(l.id);
    box.addEventListener("change", () => {
      if (!box.checked) compareIds = compareIds.filter((id) => id !== l.id);
      else if (compareIds.length < 4) compareIds.push(l.id);
      else { box.checked = false; setNotice("You can compare four apartments at once. Untick one first.", "warning"); window.scrollTo(0, 0); }
      keepCompare();
    });
    cmp.append(box, el("span", "", "Compare"));
    status.append(cmp);
    main.append(commuteLine(item), fansLine(item));
    row.append(photoOf(item), main, status);

    const foot = el("div", "saved-foot-row");
    const say = el("div", "saved-notes");
    const line = (label, text) => { const p = el("p"); p.append(el("b", "", `${label} `), document.createTextNode(text)); say.append(p); };
    if (pipe.tour_time) line("Tour", pipe.tour_time);
    if (pipe.next_action) line("Next", `${pipe.next_action}${pipe.follow_up_due ? `, by ${fmtDate(pipe.follow_up_due)}` : ""}`);
    if (note) line("Note", note);
    const edit = el("button", "text-btn is-link", editing === item.listing_id ? "Cancel" : say.childNodes.length ? "Edit notes" : "Add a tour time or note");
    edit.type = "button";
    edit.addEventListener("click", () => {
      if (editing === item.listing_id) drafts.delete(editing);
      editing = editing === item.listing_id ? null : item.listing_id;
      renderSaved();
    });
    foot.append(say, edit);
    row.append(foot);
    if (editing === item.listing_id) row.append(notesForm(item, pipe, note));
    return row;
  }

  function notesForm(item, pipe, note) {
    const form = el("form", "saved-form");
    const draft = drafts.get(item.listing_id) || {};
    const field = (label, value, attrs) => {
      const wrap = el("label", "field");
      const input = document.createElement("input");
      Object.assign(input, attrs, { value: draft[label] ?? value ?? "" });
      input.addEventListener("input", () => { draft[label] = input.value; drafts.set(item.listing_id, draft); });
      wrap.append(el("span", "", label), input);
      form.append(wrap);
      return input;
    };
    const tour = field("Tour time", pipe.tour_time, { placeholder: "Sat 2:00 PM", maxLength: 100 });
    const due = field("Do the next step by", pipe.follow_up_due, { type: "date" });
    const next = field("Next step", pipe.next_action, { placeholder: "Ask what the fee covers", maxLength: 1000 });
    const own = field("Note, only for you", note, { placeholder: "Left out of anything you share" });
    const save = el("button", "btn btn-ink btn-sm", "Save");
    save.type = "submit";
    form.append(save);
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      editing = null;
      drafts.delete(item.listing_id);
      updateHome(item.listing_id, { tour_time: tour.value || null, follow_up_due: due.value || null, next_action: next.value, note: own.value });
    });
    return form;
  }

  function renderSaved() {
    const scored = computeHomes();
    const saved = scored.filter(isSaved);
    const passed = scored.filter((x) => (x.listing.pipeline || {}).stage === "dropped" || (x.listing.annotation || {}).status === "rejected");
    const box = $("#saved-groups");
    box.replaceChildren();
    $("#saved-title").textContent = saved.length ? `${plural(saved.length, "saved apartment")}` : "Saved apartments";
    $("#compare-saved-btn").hidden = saved.length < 2;
    if (!saved.length) {
      const empty = el("div", "empty-box");
      const go = el("button", "btn btn-ink", "Look at apartments");
      go.type = "button";
      go.addEventListener("click", () => switchTab("homes"));
      empty.append(el("h3", "", "Nothing saved yet"), el("p", "", "Press Save on an apartment you like and it lands here, where you can keep track of calls, tours and notes."), go);
      box.append(empty);
    }
    GROUPS.forEach(([title, stages]) => {
      const list = saved.filter((x) => stages.includes((x.listing.pipeline || {}).stage || "found"));
      if (!list.length) return;
      const group = el("section", "saved-group");
      const head = el("h2", "", title);
      head.append(el("span", "group-count", String(list.length)));
      group.append(head, ...list.map(savedRow));
      box.append(group);
    });
    const theirs = scored.filter((x) => !saved.includes(x) && !passed.includes(x) && fansOf(x).length);
    if (theirs.length) {
      const group = el("section", "saved-group");
      const head = el("h2", "", "Your roommates like");
      head.append(el("span", "group-count", String(theirs.length)));
      group.append(head, ...theirs.map((item) => homeCard(item, {})));
      box.append(group);
    }
    if (passed.length) {
      const group = el("details", "saved-group saved-passed");
      group.append(el("summary", "", `Not for us (${passed.length})`));
      passed.forEach((item) => {
        const row = el("p", "passed-row");
        const back = el("button", "text-btn is-link", "Bring it back");
        back.type = "button";
        back.addEventListener("click", () => updateHome(item.listing_id, { stage: "found" })); // to the list, not to Saved
        row.append(el("span", "", `${nameOf(item)}${(item.listing.annotation || {}).note ? `. ${item.listing.annotation.note}` : ""}`), back);
        group.append(row);
      });
      box.append(group);
    }

    const events = $("#events-list");
    const titles = new Map(state.listings.map((l) => [String(l.id), splitTitle(l.title || l.address || l.id)[0]]));
    events.replaceChildren(...(state.events.length ? state.events.slice(0, 15).map((ev) => {
      const li = el("li");
      const who = ev.listing_id ? titles.get(String(ev.listing_id)) || ev.listing_id : "";
      li.append(el("span", "", `${who ? `${who}: ` : ""}${String(ev.summary || "").replace(/_/g, " ")}`), el("span", "event-time", (ev.occurred_at || "").slice(0, 16).replace("T", " ")));
      return li;
    }) : [el("li", "", "Nothing yet.")]));
  }

  // ------------------------------------------------------------------ Brief, Household & Sources Tab
  // Each box follows the search it was filled from. One that someone has typed in keeps what they typed until its own limit changes.
  function fill(id, value) {
    const input = $(id);
    const now = String(value ?? "");
    if (input.dataset.from === now) return;
    input.dataset.from = now;
    if (input.type === "checkbox") input.checked = value === true; else input.value = now;
  }

  function renderBriefForm({ afresh = false } = {}) {
    if (afresh) $$("#setup-form [data-from]").forEach((input) => { delete input.dataset.from; });
    const s = state.config.search || {};
    fill("#setup-city", state.config.city);
    fill("#setup-residents", residentsCount());
    fill("#setup-currency", currencyCode());
    fill("#setup-timezone", state.config.timezone || "UTC");
    fill("#setup-budget", budgetEach() === null ? null : Math.round(budgetEach() * 100) / 100);
    fill("#setup-max-rent", num(s.max_rent));
    fill("#setup-bedrooms", num(s.min_bedrooms));
    fill("#setup-bathrooms", num(s.min_bathrooms));
    fill("#setup-sqft", num(s.min_sqft));
    fill("#setup-move-in", s.move_in_date);
    fill("#setup-pets", s.pets_required === true);
    fill("#setup-parking", s.parking_required === true);
  }

  // A limit changed in the bar at the top is changed in the setup forms too, or saving them would put the old one back
  let formCaps = {};
  function syncForms() {
    renderBriefForm();
    let moved = false;
    people().forEach((p) => {
      const mine = draftPeople.find((d) => d.id === p.id);
      if (mine && formCaps[p.id] !== capOf(p) && capOverrides[p.id] !== undefined) { mine.max_minutes = capOf(p); moved = true; }
      formCaps[p.id] = capOf(p);
    });
    if (moved) renderPeopleEditor();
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
    formCaps = Object.fromEntries(people().map((p) => [p.id, capOf(p)]));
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
        geoBtn.title = "Find this place on the map";
        const maybe = el("div", "p-lost p-maybe");
        const settle = (spot, via) => {
          d.lat = Number(spot.lat.toFixed(5));
          d.lon = Number(spot.lon.toFixed(5));
          latI.value = String(d.lat); lonI.value = String(d.lon);
          d.matched_address = spot.address;
          maybe.replaceChildren();
          matched.textContent = `Matched to ${spot.address}`;
          setNotice(`Located via ${via}: ${spot.address}`);
        };
        geoBtn.addEventListener("click", async () => {
          const query = dni.value.trim();
          if (!query) return;
          geoBtn.disabled = true; geoBtn.textContent = "…";
          // The old spot goes first, so an unanswered question can't be saved as the new place in the old one's position
          d.lat = d.lon = null; latI.value = lonI.value = "";
          delete d.matched_address;
          matched.textContent = "";
          maybe.replaceChildren();
          try {
            const res = await api("/api/geocode", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ address: query }) });
            if (res.matches.length) settle(res.matches[0], res.provider);
            else maybe.append(...placeChoices(res.maybe, (spot) => { dni.value = d.name = spot.matched; settle({ ...spot, address: spot.matched }, "your choice"); }));
          } catch (err) {
            setNotice(err.message, "error");
          } finally {
            geoBtn.disabled = false; geoBtn.textContent = "Lookup";
          }
        });

        dr.append(dn, latF, lonF, daysF, geoBtn);
        const matched = el("p", "matched-note", d.matched_address ? `Matched to ${d.matched_address}` : "");
        box.append(dr, maybe, matched);
      });
      list.append(box);
    });
  }

  // ------------------------------------------------------------------ Sites read in the person's own Chrome
  const Chrome = window.GoldblumChrome;
  const IN_CHROME = ["zillow", "realtor", "redfin", "rentcafe", "zumper"];

  const chromePlan = () => (demo || !state.config.city ? Promise.resolve(null) : api("/api/your-chrome").catch(() => null));

  function copyButton(text) {
    const button = el("button", "text-btn", "Copy");
    button.type = "button";
    button.addEventListener("click", async () => { await navigator.clipboard.writeText(text); button.textContent = "Copied"; });
    return button;
  }

  // Says what reading them means before anybody adds it, then the three steps Chrome asks for.
  function askForChrome(box, names) {
    const open = el("button", "btn btn-quiet btn-sm", "Read them in my Chrome");
    open.type = "button";
    box.replaceChildren(el("p", "sec-note", `${andWords(names)} ${names.length === 1 ? "isn’t" : "aren’t"} read yet, because they only answer a real browser.`), open);
    open.addEventListener("click", async () => {
      open.disabled = true;
      try {
        const { folder } = await post("/api/your-chrome/folder", {});
        const steps = el("ol", "chrome-steps");
        const step = (words, copied) => { const li = el("li", "", words); if (copied) li.append(" ", el("code", "", copied), " ", copyButton(copied)); steps.append(li); };
        if (!/Chrome\//.test(navigator.userAgent)) step("Open this page in Chrome instead of this browser:", location.origin);
        step("Open a new tab in Chrome and go to", "chrome://extensions");
        step("Turn on Developer mode, at the top right.");
        step("Press Load unpacked and pick this folder:", folder);
        box.replaceChildren(
          el("p", "", "Goldblum opens one tab for each site and turns the pages. If a site asks whether you’re human, its tab comes forward and you answer. If a site refuses, Goldblum leaves it alone."),
          el("p", "is-tight", "Most of these sites forbid reading them with a tool. One could block you, and this is the browser you use every day."),
          el("p", "", "The extension can open only their search pages and this app. What it reads goes to Goldblum on this computer and nowhere else."),
          steps, el("p", "sec-note", "Then come back here. This page notices by itself."));
      } catch (err) { open.disabled = false; setNotice(err.message, "error"); }
    });
  }

  // How much of what a site has was read, so a search that stopped early never looks finished
  function readOf(s) {
    const n = s.homes.toLocaleString();
    const said = String(s.message || "").replace(s.name, "").replace(/^: /, "").trim();
    const why = said ? ` ${said[0].toUpperCase()}${said.slice(1)}${/[.!?]$/.test(said) ? "" : "."}` : "";
    if (!s.all_read && !s.homes && said) return why[1].toLowerCase() + why.slice(2);
    if (!s.all_read) return `${s.found ? `read ${n} of its ${s.found.toLocaleString()} listings.` : `read ${plural(s.homes, "listing")}.`}${why}`;
    if (!s.found || s.homes >= s.found) return `all ${s.homes === 1 ? "of its 1 listing" : `${n} of its listings`} that match were read.`;
    return `all ${plural(s.pages, "page")} read, with ${plural(s.homes, "listing")}. The site’s own count is ${s.found.toLocaleString()}.`;
  }

  // New files are in the folder already, but Chrome only picks them up when the person reloads the extension.
  const RELOAD = "The extension has changed. Open chrome://extensions, press the reload arrow on Goldblum for Chrome, then reload this page.";
  let oldExtension = false;
  async function checkExtension() {
    const plan = Chrome.installed() ? await chromePlan() : null;
    if (!plan || plan.version === Chrome.installed()) return;
    await post("/api/your-chrome/folder", {}).catch(() => {});
    oldExtension = runActive || !Chrome.update(plan.version);
    if (oldExtension) renderHomes();
  }

  async function renderChromeSites() {
    const plan = await chromePlan();
    const sites = plan ? plan.sites : [];
    $("#chrome-sites").hidden = !sites.length;
    if (!sites.length) return;
    const ready = Chrome.installed();
    $("#chrome-list").replaceChildren(...sites.map((s) => {
      const line = el("div", "source-item");
      const refused = s.status === "refused";
      const right = el("span", "source-state");
      right.append(el("span", "muted-note", !s.on ? "Off" : refused ? "Refused" : s.homes ? `${s.homes.toLocaleString()}${s.found > s.homes ? ` of ${s.found.toLocaleString()}` : ""} listings last time` : ready ? "Ready" : "Not added yet"));
      const flip = el("button", "text-btn", s.on && !refused ? "Turn off" : "Turn on");
      flip.type = "button";
      flip.setAttribute("aria-label", `${flip.textContent} ${s.name}`);
      flip.addEventListener("click", async () => {
        flip.disabled = true;
        try { await post("/api/your-chrome/switch", { site: s.site, on: !s.on || refused }); renderChromeSites(); } catch (err) { flip.disabled = false; setNotice(err.message, "error"); }
      });
      right.append(flip);
      line.append(el("strong", "", s.name), right);
      return line;
    }));
    if (!ready) askForChrome($("#chrome-ask"), sites.map((s) => s.name));
    else if (ready === plan.version) $("#chrome-ask").replaceChildren(el("p", "sec-note", "The extension is added. These are read each time you search."));
    else {
      await post("/api/your-chrome/folder", {}).catch(() => {}); // puts the new files where Chrome looks for them
      $("#chrome-ask").replaceChildren(el("p", "is-tight", RELOAD));
    }
  }

  // The same offer under the first form, so nobody finds out afterwards that Zillow was left out.
  async function renderStartChrome() {
    const box = $("#start-chrome");
    const plan = demo ? null : await api("/api/your-chrome").catch(() => null);
    const names = plan ? plan.sites.filter((s) => s.on && s.status !== "refused").map((s) => s.name) : IN_CHROME.slice(0, 4).map((site) => SITES_IN_CHROME[site]);
    box.hidden = Boolean(demo);
    if (demo) return;
    if (Chrome.installed()) box.replaceChildren(el("p", "sec-note", `It will also read ${andWords(names.length ? names : ["no other site"])} in this Chrome, for a US city. Your list grows as they answer.`));
    else askForChrome(box, names.length ? names : ["Zillow", "Realtor.com", "Redfin", "RentCafe"]);
  }

  let reading = null; // the sites open in tabs right now
  function watchChrome(status) {
    if (reading || !status.running || !status.reading || sessionStorage.getItem("goldblum-reading") !== status.started_at) return;
    reading = Chrome.read({ api, post, changed: renderChromeRun });
  }

  function renderChromeRun(rows, over) {
    const box = $("#run-chrome");
    box.hidden = !rows.length || over;
    box.replaceChildren(...rows.map((r) => {
      const li = el("li");
      li.dataset.state = r.state;
      const ads = `${r.homes.toLocaleString()}${r.found ? ` of ${r.found.toLocaleString()}` : ""} listings`;
      const said = r.state === "waiting" ? "is asking whether you’re human. Answer it in its tab and the search carries on."
        : r.state === "reading" ? (r.homes ? `${ads} so far, page ${r.pages + 1}${r.of ? ` of ${r.of}` : ""}` : "opening")
        : r.message ? r.message.replace(r.name, "").replace(/^: /, "").trimStart() : readOf(r);
      li.append(el("b", "", r.name), " ", el("span", "", said));
      const act = (label, run) => { const b = el("button", "text-btn", label); b.type = "button"; b.setAttribute("aria-label", `${label}: ${r.name}`); b.addEventListener("click", run); li.append(" ", b); };
      if (r.state === "waiting") act("Go to it", () => reading.show(r.site));
      if (r.state !== "done") act("Skip", () => reading.skip(r.site));
      return li;
    }));
  }

  const MANAGERS = ["appfolio", "managebuilding", "showmojo"];
  function renderSourcesPanel() {
    const list = $("#source-run-list");
    const managers = $("#source-rest-list"); // a big city has over a hundred of these, so they fold away under one line
    list.replaceChildren();
    managers.replaceChildren();
    const sources = state.config.sources || [];
    const runs = state.status.runs || [];
    const latest = new Map();
    runs.forEach((r) => { if (r.source && !latest.has(r.source)) latest.set(r.source, r); });

    renderChromeSites();
    if (!sources.length) {
      list.append(el("div", "source-item", "No sources yet. Saving a brief for a city adds the ones Goldblum knows, or add your own below."));
    } else {
      sources.filter((s) => !(s.adapter === "assisted" && IN_CHROME.includes(s.browser_recipe))).forEach((s) => {
        const run = latest.get(s.id);
        const row = el("div", "source-item");
        const left = el("span");
        const dot = el("span", "source-dot");
        dot.dataset.status = run && s.enabled ? run.status : "ready";
        left.append(dot, el("strong", "", s.name || s.id), document.createTextNode({ json: " from a file", assisted: " read with your agent" }[s.adapter] || ""));
        const right = el("span", "source-state");
        right.append(el("span", "muted-note", !s.enabled ? "Off" : !run ? "Ready" : ["success", "complete", "empty"].includes(run.status) ? plural(run.count, "listing") : run.count ? `${plural(run.count, "listing")}, not all read` : "Couldn’t be read"));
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
        (MANAGERS.includes(s.adapter) ? managers : list).append(row);
      });
    }

    $("#source-rest").hidden = !managers.children.length;
    $("#source-rest summary").textContent = `Property managers’ own sites (${managers.children.length})`;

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
  let firstRun = false; // nothing was saved before this search
  let startSkipped = false;
  const TRAVEL = [["transit", "Bus or train"], ["bike", "Bike"], ["transit or bike", "Bus, train or bike"], ["walk", "Walk"], ["drive", "Drive"]];

  // The closest places to one that has no exact match, as buttons
  function placeChoices(spots, pick) {
    return [el("p", "", "The map isn’t sure about this place. Is it one of these? If not, type the full street address."), ...spots.map((spot) => {
      const choice = el("button", "btn btn-sm btn-quiet", spot.matched);
      choice.type = "button";
      choice.addEventListener("click", () => pick(spot));
      return choice;
    })];
  }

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
    field("Name", "p-name", { placeholder: "First name", maxLength: 40, autocomplete: "off" }, person.name);
    field("Workplace or school", "p-place", { placeholder: "Address or name, empty if at home", autocomplete: "off" }, person.place);
    field("Longest trip, min", "p-min", { type: "number", min: "5", max: "180", inputMode: "numeric", placeholder: "35" }, person.minutes);
    const wrap = el("label", "field p-how");
    const select = document.createElement("select");
    TRAVEL.forEach(([value, label]) => { const o = el("option", "", label); o.value = value; select.append(o); });
    select.value = person.how || "transit";
    wrap.append(el("span", "", "Gets there by"), select);
    const drop = el("button", "text-btn p-drop", "Remove");
    drop.type = "button";
    drop.addEventListener("click", () => { row.remove(); if (!$("#start-people").children.length) addStartPerson(); countStart(); });
    row.append(wrap, drop);
    if (person.lost && (person.maybe || []).length) {
      const ask = el("div", "p-lost p-maybe");
      ask.append(...placeChoices(person.maybe, (spot) => { row.querySelector(".p-place input").value = spot.matched; ask.remove(); }));
      row.append(ask);
    } else if (person.lost) row.append(el("p", "p-lost", person.why || "Couldn’t find this place on the map. Try the full street address."));
    if (state.config.no_timetable) {
      const none = el("p", "p-lost", `Goldblum has no bus or train times for ${cityName() || "this city"} yet, so pick bike, walk or drive.`);
      const check = () => { none.hidden = select.value !== "transit"; };
      select.addEventListener("change", check);
      check();
      row.append(none);
    }
    $("#start-people").append(row);
    countStart();
  }

  function countStart() {
    const n = $("#start-people").children.length;
    const each = num($("#start-budget").value);
    $("#start-count").textContent = String(n);
    $("#start-fewer").disabled = n < 2;
    $("#start-total").textContent = each === null ? "" : n > 1 ? `${fmtMoney(each * n)} a month for the whole place, split ${n} ways` : "a month";
  }

  const howOf = (modes) => (modes.includes("transit") ? (modes.includes("bike") ? "transit or bike" : "transit") : ["bike", "drive", "walk"].find((m) => modes.includes(m)));
  const cityName = () => String(state.config.city || "").replace(/\s*\(.*\)\s*$/, "");
  function openStart({ asked } = {}) {
    const search = state.config.search || {};
    const people = state.config.people || [];
    if (!$("#start-people").children.length || people.length || state.config.filled_by_agent || (state.config.not_placed || []).length) {
      $("#start-city").value = (demo ? cityName() : state.config.city) || $("#start-city").value;
      [["#start-beds", search.min_bedrooms], ["#start-baths", search.min_bathrooms], ["#start-budget", search.budget_per_person]].forEach(([id, v]) => { if (num(v) !== null) $(id).value = v; });
      if (search.move_in_date) $("#start-move-in").value = search.move_in_date;
      $("#start-people").replaceChildren();
      const lost = new Set((state.config.not_placed || []).map((p) => String(p.name || "").toLowerCase()));
      const rows = people.filter((p) => !lost.has(String(p.name || p.id).toLowerCase())).map((p) => {
        const how = howOf(p.modes || []);
        return { name: p.name || p.id, place: ((p.destinations || [])[0] || {}).name, minutes: p.max_minutes, how };
      });
      (state.config.not_placed || []).forEach((p) => rows.push({ name: p.name, place: p.place, minutes: p.minutes, how: howOf(p.modes || []), lost: true, why: p.why, maybe: p.maybe }));
      (state.config.at_home || []).forEach((name) => rows.push({ name }));
      const count = Math.max(1, rows.length || num(search.budget_per_person) !== null ? num(search.residents) || 0 : 0, rows.length);
      while (rows.length < count) rows.push({});
      rows.forEach(addStartPerson);
    }
    countStart();
    $("#start-agent").hidden = asked !== true && !state.config.filled_by_agent;
    $("#start-agent").textContent = asked === true ? "Goldblum stopped before reading any rental site. Fix what’s marked below, then press Find apartments." : "This is what you told your agent. Check it and change anything, then press Find apartments.";
    // Named before the first read, since the choice of sites is the reader's
    const sites = demo ? [] : (state.config.sources || []).filter((s) => s.enabled).map((s) => String(s.name || s.id).split(` ${cityName().split(",")[0]}`)[0]);
    $("#start-sites").hidden = !sites.length;
    $("#start-sites").textContent = `It will read ${[...new Set(sites)].join(", ").replace(/, ([^,]*)$/, " and $1")}. To leave one out, open the full setup below.`;
    $("#start-skip-text").textContent = state.listings.length ? "Nothing to change?" : "Already have listings, or want to set each source by hand?";
    $("#start-skip").textContent = state.listings.length ? "Back to the apartments" : "Open the full setup";
    renderStartChrome();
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
    const atHome = rows.filter((p) => p.name && !p.place).map((p) => p.name);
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
      work: [...rows.filter((p) => p.place).map((p) => `${p.name}: ${p.place}${p.minutes ? `, ${Math.round(p.minutes)} min` : ""}, ${p.how}`), ...atHome.map((name) => `${name}: works from home`)],
    };
    st.textContent = "";
    // Someone taken off the form is taken out of the search too; find only ever adds.
    const names = new Set(rows.filter((p) => p.place).map((p) => p.name.toLowerCase()));
    const kept = (state.config.people || []).filter((p) => names.has(String(p.name || p.id).toLowerCase()));
    try {
      const staying = (state.config.at_home || []).filter((name) => atHome.includes(name));
      if (kept.length < (state.config.people || []).length || staying.length < (state.config.at_home || []).length) await post("/api/config", { ...state.config, people: kept, at_home: staying });
      await startRun(ask);
    } catch (err) { st.textContent = err.message; st.dataset.tone = "error"; }
  }

  async function startRun(ask) {
    setNotice("");
    try {
      const status = await post("/api/find", !demo && Chrome.installed() ? { ...ask, your_chrome: true } : ask);
      if (!demo) sessionStorage.setItem("goldblum-reading", status.started_at); // this tab reads them, also after a reload
      closeStart();
      if (demo) { startSkipped = true; await loadState(); switchTab("homes"); return; }
      watchRun(status, !state.listings.length);
      window.scrollTo(0, 0);
    } catch (err) {
      if ($("#start").hidden) setNotice(err.message, "error"); else throw err;
    }
  }

  const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

  function watchRun(status, first) {
    runActive = true;
    firstRun = status.first;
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
    let shown = 0;
    const poll = async () => {
      try { status = await api("/api/find/status"); } catch (_) { setTimeout(poll, 3000); return; } // the program may be busy or restarting
      if (status.running && status.changes > shown && !saving && !unsaved) { // each site's apartments join the list as it answers
        shown = status.changes;
        await loadState({ keepWeights: !first, preserveForms: !first });
        if (first && state.listings.length) {
          first = false;
          document.body.classList.remove("is-first-run");
          $("#run-steps").open = false;
          switchTab("homes");
        }
      }
      renderRun(status);
      watchChrome(status);
      if (status.running) setTimeout(poll, 1000);
      else await endRun(status, first);
    };
    setTimeout(poll, 700);
  }

  async function endRun(status, first) {
    runActive = firstRun = false;
    if (reading) reading.stop();
    reading = null;
    $("#run-chrome").hidden = true;
    document.body.classList.remove("is-first-run");
    $("#run-stop").hidden = true;
    $("#run-change").hidden = Boolean(status.error && !state.listings.length);
    $("#run-close").hidden = false;
    $("#top-refresh-btn").disabled = false;
    if (unsaved) await saveLimits(); // changed while the search was still writing
    await loadState({ keepWeights: !first, searched: true });
    if (status.needs_answer) { // the form says what is missing beside each person, so the box above it would only repeat that
      $("#run").hidden = true;
      openStart({ asked: true });
      return;
    }
    if (status.error && !state.listings.length) openStart();
    else if (first) switchTab("homes");
    $("#run-steps").open = Boolean(status.error);
    openRun(Boolean(status.error) || status.stages.some((x) => x.id === "workplaces" && x.warnings.length));
  }

  // Once a search is over its box is one line, so the list stays where it was. Details holds the rest.
  function openRun(open) {
    $("#run").classList.toggle("is-open", open);
    $("#run-more").textContent = open ? "Hide details" : "Details";
    $("#run-more").setAttribute("aria-expanded", String(open));
  }

  function renderRun(status) {
    const now = status.stages.find((x) => x.id === status.stage);
    const result = status.result;
    const title = $("#run-title");
    const line = $("#run-line");
    line.classList.toggle("is-warn", Boolean(status.error));
    if (status.running) {
      const seconds = Math.max(0, (Date.now() - Date.parse(status.started_at)) / 1000);
      title.textContent = firstRun ? "Finding your apartments" : "Looking for new apartments";
      $("#run-time").textContent = clock(seconds);
      line.textContent = `${now ? `${now.label}. ${now.message}` : "Starting"}`;
    } else {
      title.textContent = /^Stopped/.test(status.error || "") ? "Search stopped" : status.error ? "The search did not finish" : "Search finished";
      $("#run-time").textContent = "";
      line.textContent = status.error || (result ? `${result.counts.homes.toLocaleString()} apartments, ${result.counts.new.toLocaleString()} of them new. ${result.counts.passing.toLocaleString()} fit every limit${result.counts.to_check ? `, and ${result.counts.to_check.toLocaleString()} more might` : ""}.${result.counts.untimed ? ` ${result.counts.untimed.toLocaleString()} more ${result.counts.untimed === 1 ? "has" : "have"} no commute time yet.` : ""}` : "");
    }
    $("#run-hint").hidden = !status.running;
    $("#run").classList.toggle("is-done", !status.running);
    $("#run-more").hidden = status.running;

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
      if (num(w.lat) !== null && num(w.lon) !== null) {
        const map = el("a", "", "See it on a map");
        Object.assign(map, { href: `https://www.openstreetmap.org/?mlat=${w.lat}&mlon=${w.lon}#map=16/${w.lat}/${w.lon}`, target: "_blank", rel: "noopener noreferrer" });
        li.append(document.createTextNode(" "), map);
      }
      return li;
    }));
    $("#run-places-note").textContent = `Is one of these ${lost.length ? "missing or " : ""}the wrong place? Press ${status.running ? "Stop" : "Change the search"} and give a fuller address.`;
  }

  // ------------------------------------------------------------------ Event Bindings
  function bindEvents() {
    window.addEventListener("popstate", goBack);
    window.addEventListener("pagehide", saveOnLeaving);
    $$(".tab-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
    $$("[data-tab-link]").forEach((b) => b.addEventListener("click", (e) => { e.preventDefault(); switchTab(b.dataset.tabLink); }));

    $$("[data-filter]").forEach((b) => b.addEventListener("click", () => openPop(b)));
    $("#pop-close").addEventListener("click", () => closePop(true));
    $("#pop-done").addEventListener("click", () => closePop(true));
    document.addEventListener("pointerdown", (e) => { if (popFor && !e.target.closest("#pop, [data-filter]")) closePop(); });
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      if (popFor) closePop(true);
      else if (selectedId && activeTab === "homes") closeDetail();
    });
    window.addEventListener("resize", placePop);
    $("#filters").addEventListener("scroll", placePop, { passive: true });
    $("#reset-btn").addEventListener("click", resetLimits);
    ["#search-input", "#sort-select"].forEach((s) => $(s).addEventListener("input", () => { rowLimit = PAGE; renderHomes(); }));
    $("#more-btn").addEventListener("click", () => {
      const next = rowLimit;
      rowLimit += PAGE;
      renderHomes();
      const first = $$("#listing-stack .home-open")[next];
      if (first) first.focus({ preventScroll: true });
    });
    $("#misses-btn").addEventListener("click", () => { view.misses = !view.misses; mapFitted = false; renderHomes(); });
    $("#map-peek").addEventListener("click", () => $("#view-toggle").click());
    let listAt = 0;
    $("#view-toggle").addEventListener("click", () => {
      const map = !document.body.classList.contains("is-map");
      if (map) listAt = scrollY;
      document.body.classList.toggle("is-map", map);
      scrollTo(0, map ? 0 : listAt); // back where they were in the photos
      $("#view-toggle").textContent = map ? "List" : "Map";
      window.scrollTo(0, 0);
      if (!map) return;
      mapFitted = false;
      ensureMap();
    });
    $("#new-search-btn").addEventListener("click", openStart);

    $("#load-map-btn").addEventListener("click", () => { remembers("goldblum-map", "yes"); mapAllowed = true; ensureMap(); });
    $("#zone-select").addEventListener("change", switchZone);
    $("#in-map-check").addEventListener("change", (e) => { keepToMap(e.target.checked); renderHomes(); });
    watchMapSize();
    $("#locate-listings-btn").addEventListener("click", async () => {
      const btn = $("#locate-listings-btn");
      btn.disabled = true; btn.textContent = "Locating…";
      try {
        const res = await api("/api/geocode-listings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ limit: 25 }) });
        setNotice(`Geocoded ${res.listings_updated} listing(s) via ${res.provider}.`);
        await loadState({ preserveForms: true, keepWeights: true });
      } catch (err) { setNotice(err.message, "error"); }
      finally { btn.disabled = false; btn.textContent = "Place missing addresses"; }
    });

    $("#compare-fill-btn").addEventListener("click", () => {
      compareIds = computeHomes().filter(isSaved).slice(0, 4).map((x) => x.listing.id);
      keepCompare();
      renderCompare();
    });
    $("#compare-clear-btn").addEventListener("click", () => { compareIds = []; keepCompare(); renderCompare(); });
    $("#share-btn").addEventListener("click", () => {
      const open = $("#share-box").hidden;
      $("#share-box").hidden = !open;
      $("#share-btn").setAttribute("aria-expanded", String(open));
    });
    $("#picks-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const say = $("#picks-say");
      try {
        const { saved } = await post("/api/picks", { message: $("#picks-text").value });
        await loadState({ preserveForms: true, keepWeights: true });
        $("#picks-text").value = "";
        say.textContent = saved.map((p) => `Added ${p.likes} from ${p.name}${p.not_found ? `. ${plural(p.not_found, "pick")} no longer on your list` : ""}`).join(". ") + ".";
      } catch (err) { say.textContent = err.message; }
    });
    $("#compare-saved-btn").addEventListener("click", () => {
      if (!compareIds.length) $("#compare-fill-btn").click();
      switchTab("compare");
    });

    $("#recheck-btn").addEventListener("click", async () => {
      const btn = $("#recheck-btn");
      btn.disabled = true; btn.textContent = "Checking…";
      try {
        const res = await api("/api/recheck", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ limit: 20 }) });
        setNotice(res.message);
        await loadState({ preserveForms: true, keepWeights: true });
      } catch (err) { setNotice(err.message, "error"); }
      finally { btn.disabled = false; btn.textContent = "Check the listings now"; }
    });

    const refresh = () => {
      if (demo || (state.listings.length && state.listings.every((l) => l.synthetic === true))) {
        setNotice(demo ? demo.message : "These are the demo’s invented apartments, so there is nothing to refresh. For your own search, run: goldblum --workspace my-search start", "warning");
        window.scrollTo(0, 0);
      } else if (!state.config.city) openStart();
      else startRun({});
    };
    $("#top-refresh-btn").addEventListener("click", refresh);
    $("#run-collect-btn").addEventListener("click", refresh);

        $("#start-fewer").addEventListener("click", () => { $("#start-people").lastElementChild.remove(); countStart(); });
    $("#start-budget").addEventListener("input", countStart);
    $("#people-box").addEventListener("click", openStart);
    $("#start-more").addEventListener("click", () => { addStartPerson(); $("#start-people").lastElementChild.querySelector("input").focus(); });
    $("#start-skip").addEventListener("click", () => { startSkipped = true; closeStart(); switchTab(state.listings.length ? "homes" : "brief"); });
    $("#edit-search-btn").addEventListener("click", openStart);
    $("#run-change").addEventListener("click", () => { $("#run").hidden = true; openStart(); });
    $("#start-form").addEventListener("submit", submitStart);
    $("#run-stop").addEventListener("click", async () => {
      $("#run-stop").disabled = true;
      $("#run-stop").textContent = "Stopping…";
      try { await post("/api/find/stop", {}); } catch (err) { setNotice(err.message, "error"); }
    });
    $("#run-more").addEventListener("click", () => openRun(!$("#run").classList.contains("is-open")));
    $("#run-close").addEventListener("click", () => { $("#run").hidden = true; });

    // The share and the total are one limit said two ways, so changing either changes the other
    const each = () => num($("#setup-budget").value);
    const ways = () => Math.max(1, num($("#setup-residents").value) || 1);
    ["#setup-residents", "#setup-budget"].forEach((id) => $(id).addEventListener("input", () => { $("#setup-max-rent").value = each() === null ? "" : Math.round(each() * ways()); }));
    $("#setup-max-rent").addEventListener("input", () => { const total = num($("#setup-max-rent").value); $("#setup-budget").value = total === null ? "" : Math.round(total / ways() * 100) / 100; });

    $("#setup-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const st = $("#setup-status");
      if (saving) await saveLimits();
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
              ...limits(), // the ones this form doesn't show, such as a lowest rent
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
        st.textContent = `Saved (${res.config.timezone}, ${res.config.currency}). Press Refresh to look for apartments with it.`;
        st.dataset.tone = "success";
        await loadState({ keepWeights: true, afresh: true, keepHousehold: true });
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
      if (saving) await saveLimits();
      try {
        let routing = JSON.parse($("#routing-json").value || "{}");
        routing.engine = $("#route-engine-select").value;
        routing.outbound_time = $("#route-outbound-input").value || "08:00";
        routing.return_time = $("#route-return-input").value || "17:30";
        if ($("#route-date-input").value) routing.date = $("#route-date-input").value;
        if (routing.engine === "motis") routing.motis_url = $("#motis-url-input").value.trim();
        const search = { ...limits() };
        const sharing = draftPeople.length + (state.config.at_home || []).length;
        const grown = sharing > residentsCount();
        if (grown) { // a new roommate pays a share too: the share stays, and the total grows
          const share = budgetEach();
          Object.assign(search, { residents: sharing, budget_per_person: share, max_rent: share === null ? null : share * sharing });
        }
        const cfg = { ...state.config, search, routing, people: draftPeople };
        await api("/api/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(cfg) });
        st.textContent = `Household & routing saved.${grown ? ` The rent is now split ${sharing} ways${search.max_rent ? `, up to ${fmtMoney(search.max_rent)} in all` : ""}.` : ""}`;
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
        await loadState({ preserveForms: true, keepWeights: true });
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
  window.addEventListener("message", (e) => {
    if (e.source !== window || !e.data || e.data.from !== "goldblum-extension" || e.data.type !== "ready") return;
    if (!$("#start").hidden) renderStartChrome();
    if (state.config.city) renderChromeSites();
  });
  const TABS = { map: "homes", shortlist: "homes", pipeline: "saved", homes: "homes", saved: "saved", compare: "compare", brief: "brief" }; // old links still land
  switchTab(TABS[location.hash.slice(1)] || "homes", { step: "replaceState" });
  loadState().then(async () => {
    if (!demo) setTimeout(checkExtension, 500); // the extension marks the page a moment after it opens
    if (demo) return;
    try {
      const status = await api("/api/find/status");
      if (status.running) { closeStart(); watchRun(status, !state.listings.length); }
    } catch (_) { /* the shortlist works without it */ }
  });
})();
