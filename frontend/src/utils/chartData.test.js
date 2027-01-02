import test from "node:test";
import assert from "node:assert/strict";
import { addressSymbol, loadChart } from "./chartData.js";

const ok = body => ({ ok: true, status: 200, json: async () => body });
const wait = async () => {};

test("the address names the market only where it is certain", () => {
  assert.equal(addressSymbol("hype", "perpetual"), "HYPE/USDT");
  assert.equal(addressSymbol("UBTC/USDC", "spot"), "UBTC/USDC");
  assert.equal(addressSymbol("UBTC", "spot"), null);
  assert.equal(addressSymbol("xyz:TSLA", "perpetual"), null);
  assert.equal(addressSymbol("", "perpetual"), null);
});

test("one request serves the page and the chart, then a minute of returns", async () => {
  let n = 0;
  const fetcher = async () => ok({ n: ++n });
  const [a, b] = await Promise.all([loadChart("A/USDT", "4h", { fetcher, now: 0 }), loadChart("A/USDT", "4h", { fetcher, now: 5 })]);
  assert.equal(a, b);
  assert.equal((await loadChart("A/USDT", "4h", { fetcher, now: 59_000 })).n, 1);
  assert.equal((await loadChart("A/USDT", "1d", { fetcher, now: 59_000 })).n, 2);
  assert.equal((await loadChart("A/USDT", "4h", { fetcher, now: 61_000 })).n, 3);
});

test("a restarting server is asked again; a real refusal is not, and is not kept", async () => {
  const answers = [new TypeError("Failed to fetch"), { ok: false, status: 502, json: async () => ({}) }, ok({ fine: 1 })];
  let n = 0;
  const flaky = async () => { const a = answers[n++]; if (a instanceof Error) throw a; return a; };
  assert.deepEqual(await loadChart("B/USDT", "4h", { fetcher: flaky, now: 0, wait }), { fine: 1 });
  let m = 0;
  const none = async () => { m++; return { ok: false, status: 404, json: async () => ({ detail: "No data for C/USDT" }) }; };
  await assert.rejects(loadChart("C/USDT", "4h", { fetcher: none, now: 0, wait }), /No data/);
  assert.equal(m, 1);
  await assert.rejects(loadChart("C/USDT", "4h", { fetcher: none, now: 1, wait }), /No data/);
  assert.equal(m, 2);
});
