/* The ranking's arithmetic for the browser, so a slider answers at once. It repeats housing/ranking.py line for line:
 * change one and change the other (tests/test_app.py scores the same homes with both and compares).
 *
 * Everything a filter or the sort order can move is worked out here: every limit, commutes against edited caps, and
 * the weights. What cannot move (evidence, grouping of copies, price checks) comes from the server's scores.
 *
 * Loads as a plain script (window.GoldblumRank) or with require(). */
(function (root) {
  "use strict";

  const WEIGHT_KEYS = ["rent", "commute", "bathrooms", "space", "evidence"];
  const WEEKS_PER_MONTH = 52 / 12;
  const DEFAULT_CAP = 40;
  const MIN_CAP = 15;
  const SPEC_FIELDS = ["bedrooms", "bathrooms", "sqft", "pets", "parking", "available_date", "income_restricted"];
  const LIMITED = ["Income-restricted", "Waiting list"]; // the tags search.income_restricted looks for
  const TIERS = { contact_now: 0, strong_next: 1, watch: 2, ruled_out: 3 };

  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const clamp = (v) => Math.max(0, Math.min(100, v));
  const asc = (v, worst, best) => (best <= worst ? (v >= best ? 100 : 0) : clamp(((v - worst) / (best - worst)) * 100));
  const desc = (v, best, worst) => (worst <= best ? (v <= best ? 100 : 0) : clamp(((worst - v) / (worst - best)) * 100));

  /* Python's round(): an exact half goes to the even neighbour, anything else to the nearest. */
  function round(value, digits = 0) {
    const scaled = value * 10 ** digits;
    const exactHalf = Number.isInteger(value * 2 ** (digits + 1)) && Math.abs(scaled % 1) === 0.5;
    if (exactHalf) return (2 * Math.round(scaled / 2)) / 10 ** digits;
    return Number(value.toFixed(digits));
  }

  /* routing.settle: where one person stands. A trip over the cap settles nothing while a faster mode is unanswered. */
  function settle(person, cap) {
    const p = { ...person, max_minutes: cap };
    const part = p.partial;
    if (part) {
      const settled = num(part.settled_worst);
      const pending = num(part.pending_worst);
      const over = cap !== null && settled !== null && settled > cap;
      p.complete = !part.no_trip && !part.missing && !(cap !== null && pending !== null && pending > cap);
      for (const key of ["best_mode", "daily_minutes", "weekly_minutes", "worst_leg_minutes", "bad_day_leg_minutes"]) p[key] = p.complete ? part[key] : null;
      if (over && !p.complete) p.worst_leg_minutes = settled;
      p.status = part.no_trip ? "no_trip" : over ? "over" : p.complete ? "timed" : "unknown";
    } else {
      const worst = num(p.worst_leg_minutes);
      p.complete = person.complete !== false;
      p.status = p.complete ? (cap !== null && worst !== null && worst > cap ? "over" : "timed") : "unknown";
    }
    p.over_cap = p.status === "over";
    return p;
  }

  /* A home's trips with any edited caps applied: the same rows, with where everyone stands worked out again. */
  function withCaps(ranking, caps) {
    if (!ranking) return null;
    const people = (ranking.people || []).map((p) => {
      const cap = caps && caps[p.person_id] !== undefined ? caps[p.person_id] : num(p.max_minutes);
      return settle(p, cap);
    });
    const who = (status) => people.filter((p) => p.status === status).map((p) => p.person_id);
    const over = who("over");
    return {
      ...ranking, people, complete: people.length > 0 && people.every((p) => p.complete),
      over_cap_people: over, over_cap_count: over.length, no_trip_people: who("no_trip"), untimed_people: who("unknown"),
    };
  }

  /* ranking._commute_people: one row per person whose trips are all timed. */
  function commutePeople(ranking) {
    const rows = [];
    for (const p of (ranking && ranking.people) || []) {
      const daily = num(p.daily_minutes);
      let worst = num(p.worst_leg_minutes);
      if (p.complete === false || (daily === null && worst === null)) continue;
      const oneWay = daily ? daily / 2 : worst !== null ? worst : 0;
      if (worst === null) worst = oneWay;
      const listed = (p.destinations || []).map((d) => num(d.days_per_week)).filter((d) => d !== null);
      const days = listed.length ? listed.reduce((a, b) => a + b, 0) : null;
      let weekly = num(p.weekly_minutes);
      if (weekly === null && days !== null) weekly = oneWay * 2 * days;
      const cap = Math.max(MIN_CAP, num(p.max_minutes) || DEFAULT_CAP);
      rows.push({
        person_id: String(p.person_id),
        one_way: round(oneWay, 1),
        worst_leg: round(worst, 1),
        cap: num(p.max_minutes),
        days_per_week: days,
        score: round(0.6 * desc(oneWay, cap * 0.25, cap * 1.65) + 0.4 * desc(worst, cap * 0.35, cap * 1.75), 1),
        commute_hours_month: weekly !== null ? round((weekly * WEEKS_PER_MONTH) / 60, 1) : null,
      });
    }
    return rows;
  }

  /* ranking._commute_stats: days in the office weigh each person, and the worst-off person counts again. */
  function commuteStats(ranking) {
    if (!ranking || !ranking.complete) return null;
    const people = commutePeople(ranking);
    if (!people.length) return null;
    let weights = people.map((p) => (p.days_per_week === null ? 1 : p.days_per_week));
    let total = weights.reduce((a, b) => a + b, 0);
    if (total <= 0) { weights = people.map(() => 1); total = people.length; }
    const heaviest = Math.max(...weights);
    const average = people.reduce((sum, p, i) => sum + p.score * weights[i], 0) / total;
    const worstOff = 100 - Math.max(...people.map((p, i) => ((100 - p.score) * weights[i]) / heaviest));
    return {
      people,
      worst_leg: Math.max(...people.map((p) => p.worst_leg)),
      over_cap_count: ranking.over_cap_count || 0,
      household_score: round(0.7 * average + 0.3 * worstOff, 1),
    };
  }

  /* ranking.fair_rent_split: everyone carries the same total of rent plus their own commuting time. */
  function rentSplit(rent, hoursByPerson, valueOfHour) {
    const ids = Object.keys(hoursByPerson);
    if (!ids.length) return {};
    const value = num(valueOfHour) || 0;
    const cents = round(rent * 100);
    const paying = [...ids].sort((a, b) => hoursByPerson[a] - hoursByPerson[b]);
    let level;
    for (;;) {
      level = (cents + 100 * value * paying.reduce((sum, id) => sum + hoursByPerson[id], 0)) / paying.length;
      if (paying.length === 1 || level - 100 * value * hoursByPerson[paying[paying.length - 1]] >= 0) break;
      paying.pop();
    }
    const shares = Object.fromEntries(ids.map((id) => [id, 0]));
    for (const id of paying) shares[id] = Math.max(0, Math.floor(level - 100 * value * hoursByPerson[id]));
    const left = cents - Object.values(shares).reduce((a, b) => a + b, 0);
    for (let n = 0; n < Math.abs(left); n += 1) shares[paying[n % paying.length]] += left > 0 ? 1 : -1;
    return Object.fromEntries(ids.map((id) => [id, shares[id] / 100]));
  }

  /* search.assess: which limits a home breaks, and which facts a limit needs that the listing doesn't give. */
  function assess(listing, base, search, ranking) {
    const excluded = [];
    const needs = [];
    const cost = num(base.effective_monthly_cost);
    const lowest = num(search.min_rent);
    const highest = num(search.max_rent);
    if (lowest !== null || highest !== null) {
      if (cost === null) needs.push("rent");
      else if ((highest !== null && cost > highest) || (lowest !== null && cost < lowest)) excluded.push("rent");
    }
    for (const [field, limit] of [["bedrooms", "min_bedrooms"], ["bathrooms", "min_bathrooms"], ["sqft", "min_sqft"]]) {
      const least = num(search[limit]);
      if (least === null) continue;
      const value = num(listing[field]);
      if (value === null) needs.push(field);
      else if (value < least) excluded.push(field);
    }
    for (const [field, limit] of [["pets", "pets_required"], ["parking", "parking_required"]]) {
      if (!search[limit]) continue;
      if (listing[field] === null || listing[field] === undefined) needs.push(field);
      else if (!listing[field]) excluded.push(field);
    }
    if (search.move_in_date) {
      if (!base.available_on) needs.push("available_date");
      else if (base.available_on !== "now" && base.available_on > search.move_in_date) excluded.push("available_date");
    }
    if (search.income_restricted === "exclude" && (listing.amenities || []).some((tag) => LIMITED.includes(tag))) excluded.push("income_restricted");
    else if (search.income_restricted !== "include" && (listing.amenities || []).some((tag) => LIMITED.includes(tag))) needs.push("income_restricted");
    if ((listing.amenities || []).includes("Furnished short stay")) needs.push("short_stay");
    if ((listing.amenities || []).includes("Price may be per bed")) needs.push("per_bed");
    if (ranking) {
      // A trip too long, or none at all, rules a home out even while another person's is unknown.
      if (ranking.over_cap_count > 0 || (ranking.no_trip_people || []).length) excluded.push("commute");
      else if (!ranking.complete) needs.push("commute");
    }
    return { excluded, needs_check: needs, eligible: !excluded.length, passes: !excluded.length && needs.every((f) => f === "available_date") };
  }

  /* search.might_fit: every commute is within its limit, but the ad leaves out something else that a limit needs. */
  const mightFit = (x) => x.eligible && !x.passes && !x.needs_check.includes("commute");

  function household(config, limits) {
    const search = limits || (config && config.search) || {};
    const people = (config && config.people) || [];
    const residents = Math.trunc(num(search.residents) || people.length || 1);
    const budget = num(search.budget_per_person) ?? (num(search.max_rent) !== null ? num(search.max_rent) / residents : null);
    return { residents, budget, hourValue: num(search.value_of_time_per_hour), search };
  }

  function bathsScore(baths, home) {
    if (num(baths) === null) return null;
    const target = num(home.search.min_bathrooms) || Math.max(1, home.residents * 0.75);
    return round(asc(baths, Math.max(0.5, target * 0.5), Math.max(target, home.residents)));
  }

  function spaceScore(sqft, home) {
    if (num(sqft) === null) return null;
    const least = num(home.search.min_sqft) ? home.search.min_sqft / home.residents : 250;
    return round(asc(sqft / home.residents, Math.max(150, least * 0.75), Math.max(500, least * 1.5)));
  }

  /* ranking.score_listing. `base` is the server's score for the same listing. */
  function scoreListing(listing, base, ranking, weights, home) {
    const verdict = assess(listing, base, home.search, ranking);
    const cost = num(base.effective_monthly_cost);
    const each = cost !== null ? round(cost / home.residents, 2) : null;
    const stats = commuteStats(ranking);
    const timed = stats ? stats.people : commutePeople(ranking);
    const hoursBy = Object.fromEntries(timed.map((p) => [p.person_id, p.commute_hours_month]));
    const hours = stats && timed.every((p) => p.commute_hours_month !== null) ? round(timed.reduce((sum, p) => sum + p.commute_hours_month, 0), 1) : null;
    const priced = home.hourValue !== null && hours !== null && cost !== null;
    const parts = base.components || {};
    const components = {
      rent: each === null ? null : home.budget !== null && home.budget > 0 ? round(desc(each, home.budget * 0.72, home.budget * 1.35)) : round(desc(each, 800, 2400)),
      commute: stats ? round(clamp(stats.household_score - 20 * stats.over_cap_count)) : null,
      bathrooms: bathsScore(listing.bathrooms, home),
      space: spaceScore(listing.sqft, home),
      evidence: parts.evidence ?? null,
    };
    const known = WEIGHT_KEYS.filter((k) => components[k] !== null);
    const total = WEIGHT_KEYS.reduce((sum, k) => sum + weights[k], 0);
    const knownWeight = known.reduce((sum, k) => sum + weights[k], 0);
    const coverage = total > 0 ? knownWeight / total : 1;
    const average = knownWeight > 0 ? known.reduce((sum, k) => sum + components[k] * weights[k], 0) / knownWeight : 0;
    let score = total > 0 ? average * coverage + 45 * (1 - coverage) : 0;
    const pipeline = listing.pipeline || {};
    if (!verdict.eligible) score = Math.max(0, score - 22 * verdict.excluded.length);
    if (pipeline.live_status === "unavailable") score = Math.max(0, score - 40);
    score = round(clamp(score));

    let suggested = "watch";
    if (pipeline.stage === "dropped" || (listing.annotation || {}).status === "rejected" || pipeline.live_status === "unavailable") suggested = "ruled_out";
    else if (!verdict.eligible) suggested = score >= 42 ? "watch" : "ruled_out";
    else if (!verdict.passes) suggested = "watch";
    else if (score >= 76 && (!stats || stats.over_cap_count === 0)) suggested = "contact_now";
    else if (score >= 62) suggested = "strong_next";
    if (base.price_flag && (suggested === "contact_now" || suggested === "strong_next")) suggested = "watch";
    return {
      listing_id: String(listing.id),
      score,
      coverage: round(coverage * 100),
      tier: !pipeline.tier || pipeline.tier === "auto" ? suggested : pipeline.tier,
      ...verdict,
      held: Boolean(base.held),
      approximate: base.approximate || null,
      available_on: base.available_on ?? null,
      effective_monthly_cost: cost,
      cost_per_person: each,
      components,
      commute_stats: stats,
      commute_hours_month: hours,
      commute_hours_by_person: hoursBy,
      true_monthly_cost: priced ? round(cost + hours * home.hourValue, 2) : null,
      rent_split: priced && timed.length === home.residents ? rentSplit(cost, hoursBy, home.hourValue) : null,
      beaten_by: base.beaten_by || null,
      price_flag: base.price_flag || null,
      also_on: base.also_on || [],
      group_lead: base.group_lead || String(listing.id),
    };
  }

  /* ranking.score_all: every listing scored and in rank order. data is the payload of /api/state. */
  function scoreAll(data, options) {
    const { weights, caps = {}, search = null } = options; // search: limits edited on the page, in place of the saved ones
    const byId = new Map((data.scored || []).map((s) => [String(s.listing_id), s]));
    const trips = new Map((data.rankings || []).map((r) => [String(r.listing_id), r]));
    const home = household(data.config, search);
    const out = (data.listings || []).map((listing) => {
      const ranking = withCaps(trips.get(String(listing.id)), caps);
      const item = scoreListing(listing, byId.get(String(listing.id)) || {}, ranking, weights, home);
      item.listing = listing;
      item.commute = ranking;
      return item;
    });
    // Homes that fit, then those that might, then those with no commute time yet, then those over a limit. A tier you set yourself wins.
    const chosen = (x) => ((x.listing.pipeline || {}).tier || "auto") !== "auto";
    const group = (x) => (x.passes || chosen(x) ? 0 : mightFit(x) ? 1 : x.eligible ? 2 : 3);
    const vague = (x) => Number(Boolean(x.approximate) && !chosen(x)); // an approximate commute never outranks one from an address
    const priceless = (x) => Number(group(x) === 1 && x.cost_per_person === null); // a building that names no price comes after the homes that do
    out.sort((a, b) =>
      Number(a.tier === "ruled_out") - Number(b.tier === "ruled_out")
      || Number(a.held) - Number(b.held)
      || group(a) - group(b)
      || priceless(a) - priceless(b)
      || vague(a) - vague(b)
      || (TIERS[a.tier] ?? 2) - (TIERS[b.tier] ?? 2)
      || Number(b.eligible) - Number(a.eligible)
      || b.score - a.score
      || (a.cost_per_person ?? Infinity) - (b.cost_per_person ?? Infinity) || 0
      || (a.listing_id < b.listing_id ? -1 : a.listing_id > b.listing_id ? 1 : 0));
    // The better choice has to be one itself: an edited cap or a dropped home takes the comparison away.
    const items = new Map(out.map((item) => [item.listing_id, item]));
    for (const item of out) {
      const rival = item.beaten_by && items.get(String(item.beaten_by.listing_id));
      if (item.beaten_by && (!item.eligible || !rival || !rival.eligible || rival.tier === "ruled_out")) item.beaten_by = null;
    }
    out.forEach((item, i) => { item.rank = i + 1; });
    return out;
  }

  /* What a longer limit would open up: the smallest of 5, 10 or 15 more minutes for this person that adds a home. */
  function stretch(homes, personId) {
    const gaps = [];
    for (const item of homes) {
      if (item.excluded.length !== 1 || item.excluded[0] !== "commute" || item.commute.complete === false) continue;
      const over = item.commute.people.filter((p) => p.over_cap);
      if (over.length === 1 && String(over[0].person_id) === String(personId)) gaps.push(over[0].worst_leg_minutes - over[0].max_minutes);
    }
    for (const minutes of [5, 10, 15]) {
      const homesAdded = gaps.filter((gap) => gap <= minutes).length;
      if (homesAdded) return { minutes, homes: homesAdded };
    }
    return null;
  }

  const api = { WEIGHT_KEYS, SPEC_FIELDS, round, withCaps, commuteStats, rentSplit, household, scoreAll, mightFit, stretch };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.GoldblumRank = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
