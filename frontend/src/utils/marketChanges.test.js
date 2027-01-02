import test from "node:test";
import assert from "node:assert/strict";
import { CCOPY, SPANS, measures, movers, pair, stageChange } from "./marketChanges.js";

const rows = Array.from({ length: 10 }, (_, i) => ({ day: 100 + i, uptrend: 0.3 + i / 100, downtrend: 0.4, btc: 100 + i, median_z: 0 }));
const c = z => String.fromCharCode(80 + Math.round(10 * z));
const stretch = { first: 102, last: 109, zero: 80, coins: ["AAA", "BBB", "CCC", "DDD"],
  scores: [c(0) + c(0).repeat(6) + c(1.2), c(1).repeat(7) + c(0.5), c(0.2).repeat(8), "!".repeat(7) + c(2)],
  average: { first: 101, moves: [0, 0, 0, 0, 0, 0, 0, 0, 1000] } };

test("a reading is set against the one that many days before it", () => {
  assert.deepEqual(pair([{ day: 1, v: 5 }, { day: 2, v: null }, { day: 3, v: 9 }], 1), { day: 3, v: 9, was: 5, wasDay: 1 });
  assert.equal(pair([{ day: 3, v: 9 }], 1), null);
  assert.equal(pair([], 7), null);
});

test("levels keep then and now, prices their move", () => {
  const m = Object.fromEntries(measures({ rows, fearGreed: [[108, 20], [109, 26]], stretch, days: 1 }).map(x => [x.key, x]));
  assert.equal(CCOPY.value(m.uptrend), "39%");
  assert.equal(CCOPY.was(m.uptrend), "was 38%");
  assert.equal(CCOPY.was(m.downtrend), "no change");
  assert.equal(CCOPY.value(m.fg), "26");
  assert.equal(CCOPY.was(m.fg), "was 20");
  assert.ok(Math.abs(m.btc.by - 100 / 108) < 1e-9);
  assert.equal(CCOPY.value(m.average), "+10.5%");
  assert.equal(measures({ rows, stretch, days: 7 }).find(x => x.key === "uptrend").wasDay, 102);
  assert.deepEqual(measures({ rows: [], stretch: null, days: 1 }), []);
});

test("coins are ranked by how far their score moved; a coin without both days is left out", () => {
  const m = movers(stretch, 1);
  assert.deepEqual([m.n, m.up, m.level, m.down], [3, 1, 1, 1]);
  assert.deepEqual(m.most.map(o => [o.coin, o.was, o.z, o.by]), [["AAA", 0, 1.2, 1.2]]);
  assert.deepEqual(m.least.map(o => [o.coin, o.by]), [["BBB", -0.5]]);
  assert.equal(movers(null, 1), null);
});

test("the stage then and now", () => {
  const zs = [0, 1, 2, 2, 1];
  const r = zs.map((z, i) => ({ day: i, median_z: z }));
  assert.deepEqual(stageChange(r, 1), { now: 1, was: 0 });
  assert.deepEqual(stageChange(r.slice(0, 4), 1), { now: 0, was: 0 });
  assert.equal(stageChange([], 1), null);
});

test("no forecast words, and short (i) texts", () => {
  const text = [CCOPY.pop.market, CCOPY.pop.coins].map(p => p.join(" "));
  for (const t of text) { assert.ok(t.split(/\s+/).length <= 90); assert.doesNotMatch(t, /\b(will|expect|likely|predict|target|probability|odds)\b/i); }
  assert.deepEqual(SPANS.map(s => s.days), [1, 7]);
});
