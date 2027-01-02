import test from 'node:test';
import assert from 'node:assert/strict';
import { SCOPY, against, averageByDay, averageLog, binsOf, priceTicks, priceWords, trendEnds, fitLine, scoreOf, scoresOn, signed, stageAge, stagesOf, versusNow } from './marketStretch.js';
import { countWords } from './marketHistory.js';

const FORBIDDEN = /\b(will|expect\w*|likely|predict\w*|forecast\w*|probab\w*|odds|target\w*)\b/i;
const at = (...v) => v.map(x => (x == null ? '!' : String.fromCharCode(80 + Math.round(10 * x)))).join('');
const DATA = { first: 100, last: 102, zero: 80, coins: ['AAA', 'BBB', 'CCC', 'DDD', 'EEE', 'FFF'],
  scores: [at(0, 1.2, 1.5), at(null, null, -1.4), at(0, 0, -1), at(0, 0, -1.2), at(0, 0, -1.3), at(0, 0, -2)] };

test('stages turn at 0.75 from the furthest point, as in the study', () => {
  const v = [null, 0, 0.5, 0.8, 2.0, 1.3, 1.25, 0.1, -0.2, -1.5, -1.0, -0.74, -0.1, 0.2];
  const s = stagesOf(v);
  assert.deepEqual(s, [null, null, null, 0, 0, 0, 1, 1, 2, 2, 2, 3, 3, 0]);
  assert.equal(stageAge(s, 5), 3); assert.equal(stageAge(s, 8), 1);
  assert.deepEqual(stagesOf(v.slice(0, 9)), s.slice(0, 9));           // later days never change a stage
});

test('scores decode, and a coin is read against the rest', () => {
  assert.equal(scoreOf(DATA, 0, 101), 1.2);                            // its character is a backslash
  assert.equal(scoreOf(DATA, 1, 100), null); assert.equal(scoreOf(DATA, 0, 99), null);
  const all = scoresOn(DATA, 102);
  assert.equal(all.length, 6); assert.equal(scoresOn(DATA, 100).length, 5); assert.deepEqual(scoresOn(null, 1), []);
  const a = against(all, 'AAA', -1.25);
  assert.ok(a.top && a.lower === 1); assert.equal(SCOPY.compare(a), '2.8 above the typical coin, higher than 100% of coins');
  const f = against(all, 'FFF', -1.25);
  assert.ok(!f.top); assert.equal(SCOPY.compare(f), '0.8 below the typical coin, lower than 100% of coins');
  assert.equal(against(all, 'ZZZ', 0), null);
});

test('the average coin: today is 1, the line and the gap', () => {
  const moves = Array(320).fill(100);                                  // +1% a day in log terms: on its own line
  const a = averageLog({ first: 11, moves });
  assert.equal(a.first, 10); assert.equal(a.log.length, 321); assert.equal(a.log[320], 0); assert.ok(Math.abs(a.log[0] + 3.2) < 1e-9);
  const m = averageByDay({ average: { first: 11, moves } });
  assert.equal(m.get(330).v, 1); assert.ok(Math.abs(m.get(330).gap) < 1e-9); assert.equal(m.get(308).trend, null); assert.ok(m.get(309).trend > 0);
  const fall = averageByDay({ average: { first: 11, moves: [...moves.slice(1), -3000] } });
  assert.ok(fall.get(330).gap < -0.2);
  assert.equal(averageByDay(null).size, 0);
  const [v, s] = fitLine([1, 3, 5]); assert.ok(Math.abs(v - 1) < 1e-12 && Math.abs(s - 2) < 1e-12);
});

test('bars hold every coin once, the ends take what is past them, and each says its range', () => {
  const all = [-4.2, -3, -2.9, -1.3, -1.25, -1, 0, 1.2, 2.99, 3, 4.4].map((z, i) => ({ coin: `C${i}`, z }));
  for (const step of [0.5, 0.25]) {
    const b = binsOf(all, step);
    assert.equal(b.length, 6 / step); assert.equal(b.flat().length, all.length);
    assert.ok(b[0].some(o => o.z === -4.2) && b[b.length - 1].some(o => o.z === 4.4));
  }
  const b = binsOf(all, 0.5);
  assert.deepEqual(b[3].map(o => o.z), [-1.3, -1.25]); assert.deepEqual(b[4].map(o => o.z), [-1]); assert.deepEqual(b[6].map(o => o.z), [0]);
  assert.equal(SCOPY.slice(3, 0.5, 2), '−1.5 to −1.0 · 2 coins'); assert.equal(SCOPY.slice(0, 0.5, 1), 'Below −2.5 · 1 coin'); assert.equal(SCOPY.slice(23, 0.25, 3), '+2.75 or more · 3 coins');
});

test('the line on a past day uses only the days up to it', () => {
  const log = Array.from({ length: 420 }, (_, i) => Math.sin(i / 20) + i / 200);
  const all = trendEnds(log), cut = trendEnds(log.slice(0, 350));
  assert.equal(all[298], null); assert.ok(all[299] != null); assert.equal(all[349], cut[349]);
});

test('price ticks and their words', () => {
  assert.deepEqual(priceTicks(Math.log(0.18), Math.log(0.6)).sort((a, b) => a - b).map(priceWords), ['$0.2', '$0.3', '$0.5']);
  assert.equal(priceWords(97000), '$97k'); assert.equal(priceWords(0.000012), '$1.2e−5'); assert.equal(priceWords(150), '$150');
});

test('numbers and words', () => {
  assert.equal(signed(-1.23), '−1.2'); assert.equal(signed(-0.04), '0.0'); assert.equal(signed(2, 0), '+2');
  assert.equal(versusNow(0.8), '−20%'); assert.equal(versusNow(2.5), '+150%'); assert.equal(versusNow(24.4), '×24');
  const texts = [...SCOPY.stages, ...Object.values(SCOPY.trailed), SCOPY.middle, SCOPY.summary(-1.2, 3, 19).join(''), ...Object.values(SCOPY.pop).flat()];
  for (const t of texts) assert.ok(!FORBIDDEN.test(t) && !/larsson/i.test(t), t);
  for (const p of Object.values(SCOPY.pop)) assert.ok(countWords(p.join(' ')) <= 100, p[0]);
  assert.equal(SCOPY.summary(-1.2, 3, 19).join(''), 'The typical coin scores −1.2: stretched below its own trend, less than before. Day 19.');
});
