// Run by tests/test_app.py, which hands over Python's own answers for the same homes.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";
import assert from "node:assert/strict";

const require = createRequire(import.meta.url);
const rank = require("../housing/web/rank.js");
const cases = JSON.parse(readFileSync(process.env.GOLDBLUM_CASES, "utf8"));
const FIELDS = ["listing_id", "score", "coverage", "tier", "held", "approximate", "eligible", "passes", "excluded", "needs_check", "available_on", "effective_monthly_cost", "cost_per_person",
  "components", "commute_hours_month", "commute_hours_by_person", "true_monthly_cost", "rent_split", "also_on", "group_lead"];

for (const item of cases) {
  test(`the browser ranks like Python: ${item.name}`, () => {
    const got = rank.scoreAll(item.state, { weights: item.weights, caps: item.caps, search: item.search });
    const slim = (row) => Object.fromEntries(FIELDS.map((k) => [k, row[k]]));
    const sorted = (row) => ({ ...row, excluded: [...row.excluded].sort(), needs_check: [...row.needs_check].sort() });
    assert.deepEqual(got.map((row) => sorted(slim(row))), item.expected.map((row) => sorted(slim(row))));
    if (item.standing) assert.deepEqual(Object.fromEntries(got.map((row) => [row.listing_id, row.commute.people.map((p) => p.status)])), item.standing);
    got.forEach((row, i) => {
      const python = item.expected[i].commute_stats;
      assert.deepEqual(row.commute_stats && row.commute_stats.people, python && python.people);
      assert.equal(row.commute_stats && row.commute_stats.household_score, python && python.household_score);
    });
  });
}

test("rounding matches Python on halves and near-halves", () => {
  assert.deepEqual([0.5, 1.5, 2.5, 62.5].map((v) => rank.round(v)), [0, 2, 2, 62]);
  assert.deepEqual([[0.25, 1], [0.35, 1], [2.675, 2], [1.125, 2], [17.45, 1]].map(([v, d]) => rank.round(v, d)), [0.2, 0.3, 2.67, 1.12, 17.4]);
});

test("a stretch counts only homes that one person's limit alone rules out", () => {
  const home = (...over) => ({ excluded: ["commute"], commute: { people: over.map(([id, worst]) => ({ person_id: id, over_cap: worst > 30, worst_leg_minutes: worst, max_minutes: 30 })) } });
  const homes = [home(["a", 34], ["b", 20]), home(["a", 33], ["b", 31]), home(["a", 38], ["b", 10]), { excluded: ["rent"] }, { excluded: ["rent", "commute"] }];
  assert.deepEqual(rank.stretch(homes, "a"), { minutes: 5, homes: 1 });
  assert.equal(rank.stretch(homes, "b"), null);
});
