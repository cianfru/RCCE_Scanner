import test from "node:test";
import assert from "node:assert/strict";
import { MCOPY, marketRows } from "./tradeMarket.js";

const data = { n: 3, rows: [
  { key: "btc_over", long: { n: 2, wins: 1, pnl: 200 }, short: null }, { key: "btc_under", long: { n: 1, wins: 0, pnl: -50 }, short: null },
  { key: "broad_on", long: null, short: null }, { key: "broad_off", long: { n: 3, wins: 1, pnl: 150 }, short: null }] };

test("bars are scaled to the largest result, and a side without trades stays empty", () => {
  const r = marketRows(data);
  assert.deepEqual(r.map(x => x.long?.width ?? null), [100, 25, null, 75]);
  assert.equal(r[1].long.up, false);
  assert.equal(r[0].short, null);
  assert.equal(r.length, 4);
});

test("nothing to show without trades", () => {
  assert.equal(marketRows(null), null);
  assert.equal(marketRows({ n: 0, rows: [{ key: "btc_over", long: null, short: null }] }), null);
});

test("the help stays short and describes the past", () => {
  const words = MCOPY.info.join(" ").split(/\s+/).length;
  assert.ok(words <= 90, `${words} words`);
  assert.doesNotMatch(JSON.stringify(MCOPY), /\b(will|expect\w*|likely|predict\w*|target|probab\w*|odds)\b/i);
});
