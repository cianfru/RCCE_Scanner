import test from "node:test";
import assert from "node:assert/strict";
import { points, closeOf, candleEndingAt, candleBars, rebuildCandles, latest, recorded, count, slotBars } from "./coinPositioning.js";
import { groupDefinitions, COIN_GROUPS } from "./traderGroups.js";

const H4 = 14400, D = 86400;
const c0 = 1793448000;                     // 31 Oct 2026 12:00 UTC, a 4h candle open

test("points pick the measure and keep gaps", () => {
  const g = { t: [10, 20], ln: [1, null], sn: [2, null], lu: [100, null], su: [5, null] };
  assert.deepEqual(points(g, "n")[1], { t: 20, long: null, short: null });
  assert.deepEqual(points(g, "usd")[0], { t: 10, long: 100, short: 5 });
  assert.deepEqual(points(null, "n"), []);
});

test("a stored reading belongs to the candle that closed; the sweep's lands minutes later", () => {
  assert.equal(closeOf(c0 + H4, "profitable"), c0 + H4);             // stored at the close
  assert.equal(closeOf(c0 + H4 + 21 * 60, "proven"), c0 + H4);      // first snapshot after it
  assert.equal(closeOf(c0 + H4 + 50 * 60, "proven"), c0 + H4);       // a late one still describes that close
  assert.equal(candleEndingAt(c0 + H4, H4), c0);
  assert.equal(candleEndingAt(c0 + 12 * 3600, D), c0 - 12 * 3600);  // daily: the midnight close ends that day
  assert.equal(candleEndingAt(c0 + 8 * 3600, D), c0 - 12 * 3600);   // a 20:00 close is inside the same day
});

test("one bar pair per candle; the live reading goes to the current candle, never over a close", () => {
  const prof = { t: [c0, c0 + H4, c0 + H4 + 600], ln: [5, 6, 7], sn: [1, 1, 2], live: true };
  const times = [c0 - H4, c0, c0 + H4];
  assert.deepEqual(candleBars(prof, "n", H4, times, "profitable").map(b => [b.time, b.long, b.live]),
    [[c0 - H4, 5, false], [c0, 6, false], [c0 + H4, 7, true]]);  // 10 min after the close: its own candle
  const sweep = { t: [c0 + 1260, c0 + H4 + 1500, c0 + H4 + 1800 * 2], ln: [3, null, 4], sn: [1, null, 2], live: true };
  assert.deepEqual(candleBars(sweep, "n", H4, times, "proven").map(b => [b.time, b.long]),
    [[c0 - H4, 3], [c0 + H4, 4]]);                              // c0: its reading is a gap
  assert.deepEqual(candleBars({ t: [c0 + 9 * H4], ln: [1], sn: [1] }, "n", H4, times, "proven"), []);  // no candle
});

test("rebuilds per candle, joined summed, the rules change kept", () => {
  const r = [{ t: c0 + 3600, joined: 20 }, { t: c0 + 7200, joined: 14, left: 3 }, { t: c0 + 2 * H4, note: "rules" }];
  assert.deepEqual(rebuildCandles(r, H4, [c0, c0 + H4]), [
    { time: c0, joined: 34, left: 3, rules: false, hedges: false }, { time: c0 + H4, joined: 0, left: 0, rules: true, hedges: false }]);
  assert.equal(rebuildCandles([{ t: c0 + 60, note: "hedges" }], H4, [c0])[0].hedges, true);
});

test("the last 24 hours in 30-minute slots: a row fills the slot that ended before it, the live reading its own", () => {
  const S = 1800, end = c0 + 3 * S + 600;              // 10 minutes into the fourth slot
  // rows at the first sweeps after c0, c0 + S (a gap), c0 + 2 S, c0 + 3 S; then the live reading
  const g = { t: [c0 + 60, c0 + S + 120, c0 + 2 * S + 30, c0 + 3 * S + 90, end], ln: [1, 2, null, 4, 7],
              sn: [3, 4, null, 6, 5], live: true };
  const bars = slotBars(g, "n", S, end, 4);
  assert.deepEqual(bars.map(b => b.t), [c0, c0 + S, c0 + 2 * S, c0 + 3 * S]);
  assert.deepEqual(bars.map(b => b.long ?? null), [2, null, 4, 7]);    // c0 + 60 describes the slot before c0
  assert.equal(bars[0].at, c0 + S + 120);
  assert.equal(bars[3].live, true);
  // when the next row arrives, the slot the live reading was in keeps a reading as new or newer
  const later = { t: [...g.t.slice(0, 4), c0 + 4 * S + 80], ln: [1, 2, null, 4, 8], sn: [3, 4, null, 6, 5], live: false };
  const next = slotBars(later, "n", S, c0 + 4 * S + 80, 5);
  assert.equal(next[3].long, 8);
  assert.equal(next[3].at, c0 + 4 * S + 80);
});

test("proven traders are read once an hour: 24 slots fill the day", () => {
  const S = 3600, t = Array.from({ length: 24 }, (_, i) => c0 + (i + 1) * S + 1200);
  const g = { t: [...t, t[23]], ln: [...t.map((_, i) => i), 23], sn: t.map(() => 1).concat(1), live: true };
  const bars = slotBars(g, "n", S, t[23], 24);
  assert.ok(bars.every(b => b.long != null));
  assert.equal(bars[23].live, true);
});

test("latest, recorded and counts", () => {
  const p = points({ t: [1, 2], ln: [3, null], sn: [1, null] }, "n");
  assert.equal(latest(p).t, 1);
  assert.equal(latest([]), null);
  assert.equal(recorded(p), true);
  assert.deepEqual([count(null), count(7), count(12_400)], ["—", "7", "12K"]);
});

test("definitions: live counts, the overlap, and no forecast words", () => {
  const d = groupDefinitions({ money_printer_count: 429, smart_money_count: 60, elite_count: 49 });
  assert.match(d.profitable, /429 on the list now/);
  assert.match(d.large, /^Large accounts: 60 Hyperliquid accounts .*among the 300 largest accounts \(49 now\)/);
  assert.match(d.tracked, /440 wallets/);
  assert.doesNotMatch(groupDefinitions().profitable, /on the list now/);
  assert.match(groupDefinitions().large, /^Large accounts: about 60 /);
  const zero = groupDefinitions({ money_printer_count: 0, smart_money_count: 0, elite_count: 0 });  // just after a start
  assert.doesNotMatch(zero.profitable, /on the list now/);
  assert.match(zero.large, /^Large accounts: about 60 /);
  assert.doesNotMatch(zero.tracked, /\d/);
  assert.match(d.proven, /\$500K and up that have made \$1M or more/);
  const words = /\b(will|expect\w*|likely|predict\w*|forecast\w*|probab\w*|odds|target\w*|money printer|smart money|larsson)\b/i;
  for (const s of [...Object.values(d), ...COIN_GROUPS.flatMap(x => [x.name, x.sub])]) assert.doesNotMatch(s, words, s);
});
