// Pure helpers and copy for the Market page's What changed tab: the market's latest closed day against the day before, or
// against a week before. Everything comes from what the page already loads (/api/market-history and /api/market-stretch).
import { readingAgo } from "./marketCycles.js";
import { dayDate } from "./marketHistory.js";
import { averageByDay, scoresOn, signed, stagesOf } from "./marketStretch.js";

export const SPANS = [{ key: "1d", label: "Since yesterday", days: 1 }, { key: "1w", label: "Since last week", days: 7 }];
export const FEW = 6;                     // coins named on each side

// The newest reading and the one `days` before it: { day, v, was, wasDay } or null. points: [{ day, v }], oldest first.
export function pair(points, days) {
  const xs = points.filter(p => p.v != null);
  const now = xs[xs.length - 1], then = readingAgo(xs, days);
  return now && then ? { day: now.day, v: now.v, was: then.v, wasDay: then.day } : null;
}

// The measures in reading order. Levels stand on a track from lo to hi; prices are a move in percent from the middle.
export function measures({ rows, fearGreed = [], stretch, days }) {
  const of = f => rows.map(r => ({ day: r.day, v: f(r) }));
  const share = k => of(r => (r[k] == null ? null : 100 * r[k]));
  const avg = [...averageByDay(stretch)].map(([day, a]) => ({ day, v: a.v }));
  const level = (key, points, lo, hi, digits = 0) => { const p = pair(points, days); return p && { key, kind: "level", lo, hi, digits, ...p, by: p.v - p.was }; };
  const price = (key, points) => { const p = pair(points, days); return p && p.was > 0 ? { key, kind: "price", ...p, by: 100 * (p.v / p.was - 1) } : null; };
  return [
    price("average", avg), price("btc", of(r => r.btc || null)),
    level("uptrend", share("uptrend"), 0, 100), level("downtrend", share("downtrend"), 0, 100),
    level("fg", fearGreed.map(([day, v]) => ({ day, v })), 0, 100),
  ].filter(Boolean);
}

// The stage then and now: { now, was } as indexes, or null before the first stage.
export function stageChange(rows, days) {
  const st = stagesOf(rows.map(r => r.median_z));
  const p = pair(rows.map((r, i) => ({ day: r.day, v: st[i] })), days);
  return p && { now: p.v, was: p.was };
}

// Every coin with a score on both days by how far it moved: counts, and the furthest up and down. Scores carry one decimal.
export function movers(stretch, days, few = FEW) {
  if (!stretch?.coins?.length) return null;
  const then = new Map(scoresOn(stretch, stretch.last - days).map(o => [o.coin, o.z]));
  const all = scoresOn(stretch, stretch.last).filter(o => then.has(o.coin))
    .map(o => ({ coin: o.coin, z: o.z, was: then.get(o.coin), by: Math.round(10 * (o.z - then.get(o.coin))) / 10 }));
  if (!all.length) return null;
  const up = all.filter(o => o.by > 0).sort((a, b) => b.by - a.by || (a.coin < b.coin ? -1 : 1));
  const down = all.filter(o => o.by < 0).sort((a, b) => a.by - b.by || (a.coin < b.coin ? -1 : 1));
  return { day: stretch.last, n: all.length, up: up.length, down: down.length, level: all.length - up.length - down.length,
    most: up.slice(0, few), least: down.slice(0, few) };
}

const word = (m, v) => (m.key === "fg" ? `${Math.round(v)}` : `${Math.round(v)}%`);
export const CCOPY = {
  span: "Compare with",
  names: { average: "Average coin", btc: "Bitcoin", uptrend: "In uptrend", downtrend: "In downtrend", fg: "Fear & Greed" },
  value: m => (m.kind === "price" ? `${signed(m.by)}%` : word(m, m.v)),
  was: m => (m.kind === "price" ? "" : Math.round(m.v) === Math.round(m.was) ? "no change" : `was ${word(m, m.was)}`),
  dates: p => `${dayDate(p.wasDay, false)} to ${dayDate(p.day, false)}`,
  coins: "Coins that moved most", up: "Climbed", down: "Slipped",
  counts: m => [`${m.up} up`, `${m.level} level`, `${m.down} down`],
  none: "None",
  loading: "Loading…", nothing: "Not enough days to compare.",
  pop: {
    market: ["The latest finished day against the day before, or a week before. Days close at 00:00 UTC.",
      "On each line the ring is then and the dot is now. Prices show their move. What happened, not what comes next."],
    coins: ["Each coin's score is how far its price stands from its own 300-day trend line, against how far it usually is; 0 is usual.",
      "The ring is then, the dot is now. The bar counts every coin whose score rose, held or fell. Context, not a signal."],
  },
};
