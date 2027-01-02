import test from "node:test";
import assert from "node:assert/strict";
import { change, coinRows, inRange, pct, share, signed } from "./provenTraders.js";

const D = 86400;
test("share and labels", () => {
  assert.equal(share(3, 1), 0.75); assert.equal(share(0, 0), null);
  assert.equal(pct(0.404), "40%"); assert.equal(pct(null), "—");
  assert.deepEqual([signed(3), signed(-2), signed(0)], ["+3", "−2", "0"]);
});
test("range and change start at the first reading inside it", () => {
  const p = [[0, 1, 9, 0, 0], [5 * D, 4, 6, 0, 0], [10 * D, 7, 3, 0, 0]];
  assert.equal(inRange(p, 7).length, 2);
  assert.deepEqual(change(inRange(p, 7)), { from: [4, 6], ts: 5 * D });
  assert.equal(change(p.slice(2)), null); assert.deepEqual(inRange([], 7), []);
});
test("coins with few traders are left out, most held first", () => {
  const rows = coinRows({ A: [[0, 1, 1, 5, 5]], B: [[0, 2, 1, 1, 1], [D, 3, 4, 10, 20]], C: [[D, 9, 1, 1, 1]] }, 7);
  assert.deepEqual(rows.map(r => r.coin), ["C", "B"]);
  assert.deepEqual([rows[1].wasLong, rows[1].wasShort], [2, 1]);
});
