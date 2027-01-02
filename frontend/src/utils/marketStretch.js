// Pure helpers and copy for the market as a whole by stretch (/api/market-stretch): the Market page's Stages tab and the
// Chart tab's average coin. Scores are the engine's daily z; the typical coin is the median (the page's median_z).
import { dayDate } from "./marketHistory.js";

export const TURN = 0.75;                 // a stage turns when the typical coin moves this far back from its furthest point
export const LINE = 300;                  // the trend line's days
const NONE = "!";

const MINUS = "−";
export const signed = (v, digits = 1) => { const r = Math.abs(v).toFixed(digits); return Number(r) === 0 ? r : `${v < 0 ? MINUS : "+"}${r}`; };

// The stage on every day from the medians up to it (the study's rule, docs/reviews/above-typical-study.md): null before the
// first 0.75 move, else 0 rally building, 1 rally fading, 2 selling off, 3 selling easing.
export function stagesOf(medians) {
  const out = [];
  let way = 0, far = null, lo = null, hi = null;
  for (const v of medians) {
    if (v == null || !Number.isFinite(v)) { out.push(null); continue; }
    if (way === 0) {
      lo = lo == null ? v : Math.min(lo, v);
      hi = hi == null ? v : Math.max(hi, v);
      way = v - lo >= TURN ? 1 : hi - v >= TURN ? -1 : 0;
      far = v;
      if (way === 0) { out.push(null); continue; }
    }
    far = way > 0 ? Math.max(far, v) : Math.min(far, v);
    if (way * (far - v) >= TURN) { way = -way; far = v; }
    out.push(v >= 0 ? (way > 0 ? 0 : 1) : (way < 0 ? 2 : 3));
  }
  return out;
}

// How many days the stage has lasted on day i, this one included.
export function stageAge(stages, i) {
  let n = 1;
  while (i - n >= 0 && stages[i - n] === stages[i]) n++;
  return n;
}

// A coin's score on a day, or null.
export function scoreOf(data, k, day) {
  const c = data.scores[k]?.[day - data.first];
  return c == null || c === NONE ? null : (c.charCodeAt(0) - data.zero) / 10;
}

// Every coin with a score on the day: [{ coin, z }].
export const scoresOn = (data, day) => (data?.coins || []).map((coin, k) => ({ coin, z: scoreOf(data, k, day) })).filter(o => o.z != null);

// The coins by score in bars `step` wide from -EDGE to EDGE; those past an end stand in its last bar.
export const EDGE = 3;
export function binsOf(all, step) {
  const n = Math.round((2 * EDGE) / step), out = Array.from({ length: n }, () => []);
  for (const o of all) out[Math.max(0, Math.min(n - 1, Math.floor((o.z + EDGE) / step + 1e-9)))].push(o);
  return out;
}

// The average coin's log price by day, 0 on its latest: { first, log }; `first` is the day before the first move.
export function averageLog(avg) {
  const log = [0];
  for (const m of avg.moves) log.push(log[log.length - 1] + m / 10_000);
  const end = log[log.length - 1];
  return { first: avg.first - 1, log: log.map(v => v - end) };
}

// The straight line that best fits the values: [value at the first, step].
export function fitLine(y) {
  const n = y.length, mid = (n - 1) / 2;
  let a = 0, b = 0, c = 0;
  for (const v of y) a += v / n;
  for (let k = 0; k < n; k++) { b += (k - mid) * (y[k] - a); c += (k - mid) ** 2; }
  b /= c;
  return [a - b * mid, b];
}

// Where the LINE-day trend line stands on each day (null before there are LINE days).
export function trendEnds(log) {
  return log.map((_, i) => { if (i < LINE - 1) return null; const [a, b] = fitLine(log.slice(i - LINE + 1, i + 1)), v = a + b * (LINE - 1); return Number.isFinite(v) ? v : null; });
}

// The average coin by day for the chart: { v: price against its latest (1 = today's), trend, gap (share from its line) }.
export function averageByDay(data) {
  const out = new Map();
  if (!data?.average?.moves?.length) return out;
  const { first, log } = averageLog(data.average);
  const ends = trendEnds(log);
  log.forEach((v, i) => out.set(first + i, { v: Math.exp(v), trend: ends[i] == null ? null : Math.exp(ends[i]), gap: ends[i] == null ? null : Math.exp(v - ends[i]) - 1 }));
  return out;
}

// A coin against the rest on one day: its score, the distance from the typical coin, and the share of other coins it beats.
export function against(all, coin, typical) {
  const me = all.find(o => o.coin === coin);
  if (!me) return null;
  const rest = all.filter(o => o.coin !== coin);
  const lower = rest.filter(o => o.z < me.z).length / rest.length, higher = rest.filter(o => o.z > me.z).length / rest.length;
  return { z: me.z, diff: me.z - typical, lower, higher, top: higher < 0.2 };
}

// A price against the latest, on the chart's axis: "−20%", "+150%", and past ten times "×24".
export const versusNow = v => (v >= 10 ? `×${Math.round(v)}` : `${signed(100 * (v - 1), 0)}%`);

// Price ticks between two log prices, 1, 1.5, 2, 3, 5 and 7 of each power of ten; and a price in few characters.
export function priceTicks(lo, hi) {
  const out = [];
  for (let p = Math.floor(lo / Math.LN10); p <= Math.ceil(hi / Math.LN10); p++) for (const m of [1, 2, 5, 3, 7, 1.5]) out.push(m * 10 ** p);
  return out.filter(v => Math.log(v) >= lo && Math.log(v) <= hi);
}
export const priceWords = v => (v >= 1000 ? `$${Number((v / 1000).toPrecision(3))}k` : v >= 1e-4 ? `$${Number(v.toPrecision(2))}` : `$${Number(v.toPrecision(2)).toExponential().replace("-", MINUS)}`);

export const SCOPY = {
  stages: ["Rally building", "Rally fading", "Selling off", "Selling easing"],
  summary: (z, stage, age) => [`The typical coin scores `, signed(z), `: stretched ${z < 0 ? "below" : "above"} its own trend${stage === 1 || stage === 3 ? ", less than before" : ""}. Day ${age}.`],
  find: "Find a coin", clear: "Clear", none: "No such coin here.",
  hint: "Tap or slide along the bars to name their coins. Tap a coin to compare it.",
  slice: (k, step, n) => {
    const a = -EDGE + k * step, b = a + step, d = step < 0.5 ? 2 : 1, last = Math.round((2 * EDGE) / step) - 1;
    return `${k === 0 ? `Below ${signed(b, d)}` : k === last ? `${signed(a, d)} or more` : `${signed(a, d)} to ${signed(b, d)}`} · ${n} ${n === 1 ? "coin" : "coins"}`;
  },
  top: "Furthest above", bottom: "Furthest below",
  all: n => `Show all ${n}`, fewer: "Show fewer",
  noScores: d => `Scores of single coins go back to ${d}.`,
  noScore: c => `${c} has too little history on this day.`,
  compare: a => { const up = a.diff >= 0; return `${Math.abs(a.diff) < 0.05 ? "level with" : `${Math.abs(a.diff).toFixed(1)} ${up ? "above" : "below"}`} the typical coin, ${up ? "higher" : "lower"} than ${Math.round(100 * (up ? a.lower : a.higher))}% of coins`; },
  // docs/reviews/above-typical-study.md: the two stages where it held on every check, or for most coins.
  trailed: { 2: "In past sell-offs, most coins this far above the rest trailed the market over the next 30 days.",
    3: "In past easings, coins this far above the rest trailed the market by about 3 points over the next 30 days." },
  coins: "Where the coins stand",
  below: "stretched below", usual: "usual", above: "stretched above", typical: "typical coin",
  noCoins: d => `Single coins go back to ${d}.`,
  time: "The typical coin through time",
  latest: "Latest",
  line: c => `${c || "The average coin"} and its trend line`,
  gapTime: "gap from its trend line", drag: "Drag along it to go back", score: z => `score ${signed(z)}`,
  keys: { price: "price", line: "trend line", gap: "gap" },
  noLine: "no trend line yet: under 300 days of prices",
  under: "of coins below their trend line", rising: "of trend lines pointing up",
  loading: "Loading…", failed: "This is unavailable right now.",
  average: "Average coin", fromLine: g => `${signed(100 * g, 0)}% from its trend line`, trend: "trend line",
  pop: {
    stage: ["The score: how far a coin's price is from the straight line that best fits its last 300 days, against how far it usually is. 0 is usual. The typical coin is the one in the middle.",
      "The stage: above or below usual, and growing or easing. It turns when the typical coin moves 0.75 back from its furthest point.",
      "Since 2021 the score was back at usual before a new extreme after 13 of 14 easings and 10 of 11 fadings. Prices were less clear: lower by then after 5 of 10 easings and 8 of 10 fadings. Context, not a signal."],
    coins: ["How many coins stand at each score.",
      "The highest fifth of coins over the next 30 days, against the market, since 2019 with coins that died included: about 3 points behind in an easing (on every check) and a sell-off (most coins, not the average), about 2 behind as a rally builds, no difference as it fades.",
      "It says which coins trailed, not which fell. Context, not a signal."],
    time: ["The typical coin's score each day, coloured by stage. Drag along it to go back: everything here follows. A chosen coin is the white line."],
    line: ["The average coin: each day's average move of all coins, chained into one price.",
      "Drag to any day: the line is drawn as it stood then, over the 300 days before. Under it, the gap on every day.",
      "As the line comes down after a long fall, the gap closes even when the price does not rise. Coins that died are missing. Most coins lost most of their price since 2021, so over all years it falls."],
  },
};

export const dayWords = dayDate;
