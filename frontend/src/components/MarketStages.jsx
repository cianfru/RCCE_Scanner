import { useEffect, useMemo, useRef, useState } from "react";
import Tabs from "./Tabs.jsx";
import { Info, loadStretch } from "./MarketHistorySections.jsx";
import { useWidth } from "./MarketHistoryChart.jsx";
import { apiFetch } from "../edge.js";
import { dayDate, monthOf, yearOf } from "../utils/marketHistory.js";
import { LINE, SCOPY, against, averageLog, fitLine, scoreOf, scoresOn, signed, stageAge, stagesOf } from "../utils/marketStretch.js";

// The market page's first tab: the market as a whole by stretch (owner, 1 January 2027: "move away from single coins and have
// a broader picture"). The stage, every coin as a dot with one to compare, the typical coin through time (drag to go back:
// everything follows) and the average coin, or the chosen one, with its trend line.

const RANGES = [{ key: "6m", label: "6M", days: 182 }, { key: "1y", label: "1Y", days: 365 }, { key: "all", label: "All", days: null }];
const coins = {};                                    // one coin's closes, kept for the visit
const loadCoin = c => (coins[c] ||= apiFetch(`/api/market-stretch/coin/${encodeURIComponent(c)}`).then(r => (r.ok ? r.json() : null)).catch(() => null));

function Dots({ all, typical, stage, pick, onPick }) {
  const [box, W] = useWidth();
  const H = 216, base = H - 42, step = W < 560 ? 0.2 : 0.15;
  const x = v => 12 + ((Math.max(-4.4, Math.min(4.4, v)) + 4.5) / 9) * (W - 24);
  const r = Math.max(2.3, Math.min(5, (((W - 24) / 9) * step) / 2 - 0.4));
  const bins = new Map();
  for (const o of [...all].sort((a, b) => a.z - b.z)) { const k = Math.round(o.z / step); bins.set(k, [...(bins.get(k) || []), o]); }
  const most = Math.max(1, ...[...bins.values()].map(b => b.length));
  const dy = Math.min(r * 2 + 0.9, (base - 34) / most);
  const spots = [...bins].flatMap(([k, b]) => b.sort((p, q) => (q.coin === pick) - (p.coin === pick)).map((o, j) => ({ coin: o.coin, x: x(k * step), y: base - r - 1 - j * dy })));
  const mine = spots.find(s => s.coin === pick), tx = x(typical), left = tx > W / 2;
  const tap = e => {
    const b = e.currentTarget.getBoundingClientRect(), px = e.clientX - b.left, py = e.clientY - b.top;
    let best = null, d = 26 ** 2;
    for (const s of spots) { const q = (s.x - px) ** 2 + (s.y - py) ** 2; if (q < d) { d = q; best = s; } }
    onPick(best && best.coin !== pick ? best.coin : "");
  };
  const flag = mine && Math.min(most * dy + 10, base - 44), end = mine && mine.x > W - 70;
  return <div ref={box}><svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${all.length} coins by score`} onClick={tap} className="ms-dots">
    {[-4, -2, 0, 2, 4].map(v => <g key={v}><line className="mh-grid" x1={x(v)} x2={x(v)} y1={26} y2={base} />
      <text className="mh-tick" x={x(v)} y={base + 16} textAnchor="middle">{v ? signed(v, 0) : 0}</text></g>)}
    <text className="ms-word" x={12} y={H - 5}>{SCOPY.below}</text>
    <text className="ms-word" x={x(0)} y={H - 5} textAnchor="middle">{SCOPY.usual}</text>
    <text className="ms-word" x={W - 12} y={H - 5} textAnchor="end">{SCOPY.above}</text>
    <g className={`ms-fill is-s${stage}${mine ? " is-dim" : ""}`}>{spots.filter(s => s !== mine).map(s => <circle key={s.coin} cx={s.x} cy={s.y} r={r} />)}</g>
    <line className="ms-now" x1={tx} x2={tx} y1={20} y2={base} />
    <text className="ms-word is-strong" x={tx + (left ? -6 : 6)} y={14} textAnchor={left ? "end" : "start"}>{SCOPY.typical}</text>
    {mine && <><line className="ms-now" x1={mine.x} x2={mine.x} y1={base - flag - 10} y2={mine.y} />
      <circle className="ms-mine" cx={mine.x} cy={mine.y} r={r + 2.5} />
      <text className="ms-word is-strong" x={mine.x + (end ? -7 : 7)} y={base - flag} textAnchor={end ? "end" : "start"}>{pick}</text></>}
  </svg></div>;
}

const monthTicks = (first, last, x, every, lo, hi) => {
  const out = [];
  for (let d = first; d <= last; d++) {
    const at = new Date(d * 86_400_000);
    if (at.getUTCDate() !== 1 || at.getUTCMonth() % every) continue;
    const px = x(d);
    if (px > lo && px < hi && (!out.length || px - out[out.length - 1].px > 44)) out.push({ px, label: at.getUTCMonth() ? monthOf(d) : yearOf(d) });
  }
  return out;
};

function Timeline({ days, stages, medians, from, i, setI, data, pick }) {
  const [box, W] = useWidth();
  const down = useRef(false);
  const H = 236, L = 8, R = 34, last = days.length - 1;
  const x = k => L + ((k - from) / (last - from)) * (W - L - R);
  const y = v => 14 + ((3.6 - Math.max(-4, Math.min(3.6, v))) / 7.6) * (H - 42);
  const parts = [];
  for (let a = from; a < last;) {
    let b = a;
    while (b < last && stages[b + 1] === stages[a]) b++;
    const q = Math.min(last, b + 1), line = [];
    for (let k = a; k <= q; k++) line.push(`${x(k).toFixed(1)},${y(medians[k]).toFixed(1)}`);
    parts.push({ a, s: stages[a] ?? 0, line: line.join("L"), x0: x(a), x1: x(q) });
    a = b + 1;
  }
  const c = pick ? data.coins.indexOf(pick) : -1;
  let coin = "", pen = false;
  if (c >= 0) for (let k = from; k <= last; k++) {
    const v = scoreOf(data, c, days[k]);
    if (v == null) { pen = false; continue; }
    coin += `${pen ? "L" : "M"}${x(k).toFixed(1)},${y(v).toFixed(1)}`; pen = true;
  }
  const move = e => {
    const b = e.currentTarget.getBoundingClientRect();
    setI(Math.max(from, Math.min(last, Math.round(from + ((e.clientX - b.left - L) / (W - L - R)) * (last - from)))));
  };
  const key = e => { const d = { ArrowLeft: -1, ArrowRight: 1, PageUp: -30, PageDown: 30 }[e.key]; if (d) { e.preventDefault(); setI(Math.max(from, Math.min(last, i + d))); } };
  const span = last - from, every = span < 200 ? 1 : span < 400 ? 2 : span < 800 ? 4 : 12;
  return <div ref={box}><svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} className="ms-time" tabIndex={0} role="slider" aria-label={SCOPY.time}
    aria-valuemin={from} aria-valuemax={last} aria-valuenow={i} aria-valuetext={`${dayDate(days[i])}, ${signed(medians[i])}`} onKeyDown={key}
    onPointerDown={e => { down.current = true; e.currentTarget.setPointerCapture(e.pointerId); move(e); }} onPointerMove={e => down.current && move(e)}
    onPointerUp={() => { down.current = false; }} onPointerCancel={() => { down.current = false; }}>
    {[-2, 0, 2].map(v => <g key={v}><line className={v ? "mh-grid" : "mh-zero"} x1={L} x2={W - R} y1={y(v)} y2={y(v)} />
      <text className="mh-tick" x={W - R + 6} y={y(v) + 4}>{v ? signed(v, 0) : 0}</text></g>)}
    {parts.map(p => <g key={p.a} className={`is-s${p.s}`}><path className="ms-area" d={`M${p.x0},${y(0)}L${p.line}L${p.x1},${y(0)}Z`} /><path className="ms-line" d={`M${p.line}`} /></g>)}
    {coin && <path className="ms-coin" d={coin} />}
    {monthTicks(days[from], days[last], d => x(d - days[0]), every, 20, W - R - 14).map(t => <text key={t.px} className="mh-tick" x={t.px} y={H - 5} textAnchor="middle">{t.label}</text>)}
    <line className="ms-now is-dashed" x1={x(i)} x2={x(i)} y1={8} y2={H - 24} />
    <circle className={`ms-at is-s${stages[i] ?? 0}`} cx={x(i)} cy={y(medians[i])} r={5.5} />
  </svg></div>;
}

const TICKS = [-95, -90, -80, -60, -40, -20, 0, 25, 50, 100, 200, 400, 900];

// The last 300 days to `day` of a log price, with the line that best fits them and the gap between the two.
function Trend({ log, day }) {
  const [box, W] = useWidth();
  if (!log) return <div ref={box}><p className="ms-note">{SCOPY.noLine}</p></div>;
  const H = 250, L = 8, R = 46, [a, b] = fitLine(log), p0 = log[0];
  const q = log.map(v => v - p0), l0 = a - p0, l1 = a + b * (LINE - 1) - p0, now = q[LINE - 1];
  const lo = Math.min(...q, l0, l1), hi = Math.max(...q, l0, l1);
  const y = v => 14 + ((hi - v) / (hi - lo || 1)) * (H - 52), x = k => L + (k / (LINE - 1)) * (W - L - R);
  const ticks = [];
  for (const t of [...TICKS].reverse()) { const v = Math.log(1 + t / 100); if (v >= lo && v <= hi && (!ticks.length || y(v) - ticks[ticks.length - 1].y >= 24)) ticks.push({ t, y: y(v) }); }
  const end = x(LINE - 1), first = day - LINE + 1;
  return <div ref={box}><svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${signed(100 * (Math.exp(now - l1) - 1), 0)}% from the trend line`}>
    {ticks.map(t => <g key={t.t}><line className="mh-grid" x1={L} x2={W - R} y1={t.y} y2={t.y} /><text className="mh-tick" x={W - R + 6} y={t.y + 4}>{t.t ? signed(t.t, 0) : 0}%</text></g>)}
    {monthTicks(first, day, d => x(d - first), 2, 18, W - R - 8).map(t => <text key={t.px} className="mh-tick" x={t.px} y={H - 5} textAnchor="middle">{t.label}</text>)}
    <path className="ms-price" d={`M${q.map((v, k) => `${x(k).toFixed(1)},${y(v).toFixed(1)}`).join("L")}`} />
    <line className="ms-fit" x1={x(0)} x2={end} y1={y(l0)} y2={y(l1)} />
    <line className="ms-gap" x1={end} x2={end} y1={y(l1)} y2={y(now)} />
    <text className="ms-gap-word" x={end - 9} y={(y(l1) + y(now)) / 2 + 5} textAnchor="end">{signed(100 * (Math.exp(now - l1) - 1), 0)}%</text>
  </svg></div>;
}

export default function MarketStages({ rows }) {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [range, setRange] = useState("1y");
  const [at, setAt] = useState(null);                 // a day number, or null for the latest
  const [pick, setPick] = useState("");
  const [closes, setCloses] = useState(null);
  useEffect(() => {
    let alive = true;
    loadStretch().then(d => { if (alive) { if (d) setData(d); else setFailed(true); } });
    return () => { alive = false; };
  }, []);
  useEffect(() => {
    setCloses(null);
    if (!pick) return undefined;
    let alive = true;
    loadCoin(pick).then(c => { if (alive) setCloses(c || { closes: [] }); });
    return () => { alive = false; };
  }, [pick]);
  const days = useMemo(() => rows.filter(r => r.median_z != null && (!data || r.day <= data.last)), [rows, data]);
  const stages = useMemo(() => stagesOf(days.map(r => r.median_z)), [days]);
  const avg = useMemo(() => (data ? averageLog(data.average) : null), [data]);
  if (failed) return <p className="mh-muted">{SCOPY.failed}</p>;
  if (!data || !days.length) return <p className="mh-muted">{SCOPY.loading}</p>;

  const last = days.length - 1, i = at == null ? last : Math.max(0, Math.min(last, at - days[0].day)), day = days[i].day;
  const typical = days[i].median_z, stage = stages[i] ?? 0, all = scoresOn(data, day), k = day - data.first;
  const def = RANGES.find(r => r.key === range), from = def.days ? Math.max(0, last - def.days) : 0;
  const a = pick ? against(all, pick, typical) : null;
  const words = SCOPY.summary(typical, stage, stageAge(stages, i));
  const changeRange = key => { setRange(key); const d = RANGES.find(r => r.key === key).days; if (d && i < last - d) setAt(null); };
  let log = null;
  if (pick) {
    const e = closes?.closes?.length ? day - closes.first : -1, p = e >= LINE - 1 ? closes.closes.slice(e - LINE + 1, e + 1) : [];
    if (p.length === LINE && p.every(v => v > 0)) log = p.map(Math.log);
  } else { const e = day - avg.first; if (e >= LINE - 1 && e < avg.log.length) log = avg.log.slice(e - LINE + 1, e + 1); }
  return <div className="ms">
    <div className="ms-stage"><h2>{SCOPY.stages[stage]}</h2><Info title={SCOPY.stages[stage]} paras={SCOPY.pop.stage} /></div>
    <p className="ms-sum">{words[0]}<b>{words[1]}</b>{words[2]}</p>
    <ol className="ms-steps">{SCOPY.stages.map((s, n) => <li key={s} className={`is-s${n}${n === stage ? " is-on" : ""}`} aria-current={n === stage || undefined}>{s}</li>)}</ol>

    <div className="ms-bar">
      <select aria-label={SCOPY.pick} value={pick} onChange={e => setPick(e.target.value)}>
        <option value="">{SCOPY.pick}</option>{data.coins.map(c => <option key={c}>{c}</option>)}</select>
      <span className="ms-day">{dayDate(day)}{i < last && <button type="button" className="mh-link" onClick={() => setAt(null)}>{SCOPY.latest}</button>}</span>
    </div>
    <p className="ms-compare">{!pick ? SCOPY.hint : !a ? SCOPY.noScore(pick) : <><b>{pick} {signed(a.z)}</b>, {SCOPY.compare(a)}.{a.top && SCOPY.trailed[stage] && <em>{SCOPY.trailed[stage]}</em>}</>}</p>

    <section><div className="ms-head"><h3>{SCOPY.coins}<Info title={SCOPY.coins} paras={SCOPY.pop.coins} /></h3></div>
      {all.length ? <Dots all={all} typical={typical} stage={stage} pick={pick} onPick={setPick} /> : <p className="ms-note">{SCOPY.noCoins(dayDate(data.first))}</p>}</section>

    <section><div className="ms-head"><h3>{SCOPY.time}<Info title={SCOPY.time} paras={SCOPY.pop.time} /></h3><Tabs small label="Range" items={RANGES} value={range} onChange={changeRange} /></div>
      <Timeline days={days.map(r => r.day)} stages={stages} medians={days.map(r => r.median_z)} from={from} i={Math.max(from, i)} setI={n => setAt(n === last ? null : days[n].day)} data={data} pick={pick} /></section>

    <section><div className="ms-head"><h3>{SCOPY.line(pick)}<Info title={SCOPY.line(pick)} paras={SCOPY.pop.line} /></h3>
      <span className="ms-key"><i className="is-price">{SCOPY.keys.price}</i><i className="is-line">{SCOPY.keys.line}</i><i className="is-gap">{SCOPY.keys.gap}</i></span></div>
      {pick && !closes ? <p className="ms-note">{SCOPY.loading}</p> : <Trend log={log} day={day} />}
      {k >= 0 && data.below[k] != null && data.below[k] >= 0 && <p className="ms-facts"><span><b>{data.below[k]}%</b> {SCOPY.under}</span><span><b>{data.up[k]}%</b> {SCOPY.rising}</span></p>}
    </section>
  </div>;
}
