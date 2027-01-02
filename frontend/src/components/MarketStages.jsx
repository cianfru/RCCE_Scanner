import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import Tabs from "./Tabs.jsx";
import TokenLogo from "./TokenLogo.jsx";
import { Info, loadStretch } from "./MarketHistorySections.jsx";
import { useWidth } from "./MarketHistoryChart.jsx";
import { apiFetch } from "../edge.js";
import { dayDate, monthOf, yearOf } from "../utils/marketHistory.js";
import { EDGE, LINE, SCOPY, against, averageLog, binsOf, fitLine, priceTicks, priceWords, scoreOf, scoresOn, signed, stageAge, stagesOf, trendEnds, versusNow } from "../utils/marketStretch.js";

// The market page's first tab: the market as a whole by stretch (owner, 1 January 2027: "move away from single coins and have
// a broader picture"). The stage, every coin in the bar of its score and one to compare, the typical coin through time (drag to go back:
// everything follows) and the average coin, or the chosen one, with its trend line.

const RANGES = [{ key: "6m", label: "6M", days: 182 }, { key: "1y", label: "1Y", days: 365 }, { key: "all", label: "All", days: null }];
const FEW = 6;                                       // coins a search offers
const coins = {};                                    // one coin's closes, kept for the visit
const loadCoin = c => (coins[c] ||= apiFetch(`/api/market-stretch/coin/${encodeURIComponent(c)}`).then(r => (r.ok ? r.json() : null)).catch(() => null));

// Every coin in the bar of its score, highest on top, with its logo and name: nothing has to be opened to see who is where
// (owner, 2 January 2027: the list under the bars pushed the page down). A tapped coin's reading lies over the page.
function Field({ all, typical, stage, pick, onPick, match, step, below, day, reading }) {
  const box = useRef(null), tall = useRef(null);
  const [tip, setTip] = useState(null);               // { coin, left, top } of the open reading
  const bins = binsOf(all, step), n = bins.length, used = bins.map((b, k) => (b.length ? k : -1)).filter(k => k >= 0);
  const mid = Math.max(0, Math.min(n - 1, Math.floor((typical + EDGE) / step + 1e-9)));
  const lo = Math.min(mid, ...used), hi = Math.max(mid, ...used);
  // The bars grow and shrink with the day. The charts that are dragged to change it stand below, so the page follows.
  useLayoutEffect(() => {
    const h = box.current.offsetHeight, was = tall.current;
    tall.current = h;
    if (below.current && was != null && h !== was) window.scrollBy({ top: h - was, behavior: "instant" });
    below.current = false;
  }, [day, below]);
  useEffect(() => { setTip(null); }, [day]);
  useEffect(() => {
    if (!tip) return undefined;
    const away = e => { if (!e.target.closest?.(".ms-coinbtn")) setTip(null); };
    const esc = e => { if (e.key === "Escape") setTip(null); };
    document.addEventListener("pointerdown", away); document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("pointerdown", away); document.removeEventListener("keydown", esc); };
  }, [tip]);
  const tap = (e, coin) => {
    if (coin === pick) { onPick(""); setTip(null); return; }
    const b = box.current.getBoundingClientRect(), q = e.currentTarget.getBoundingClientRect(), w = Math.min(280, b.width);
    onPick(coin);
    setTip({ coin, w, left: Math.max(0, Math.min(b.width - w, q.left - b.left + q.width / 2 - w / 2)), top: q.bottom - b.top + 6 });
  };
  const rows = [];
  for (let k = hi; k >= lo; k--) {
    const list = [...bins[k]].sort((p, q) => q.z - p.z), edge = -EDGE + (k + 1) * step, cells = list.map(o => <li key={o.coin}>
      <button type="button" className={`ms-coinbtn${match && !match(o.coin) ? " is-off" : ""}`} aria-pressed={o.coin === pick} aria-label={`${o.coin} ${signed(o.z)}`} onClick={e => tap(e, o.coin)}>
        <TokenLogo symbol={`${o.coin}/USDT`} size={24} /><span data-long={o.coin.length > 5 || undefined}>{o.coin}</span></button></li>);
    if (k === mid) cells.splice(list.filter(o => o.z >= typical).length, 0, <li key="-typical" className="ms-typical"><b>{signed(typical)}</b><span>{SCOPY.middle}</span></li>);
    rows.push(<div key={k} className={`ms-row${Math.abs(edge) < 1e-9 ? " is-zero" : ""}`}>
      {k < n - 1 && Math.abs(edge * 2 - Math.round(edge * 2)) < 1e-9 && <i>{Math.abs(edge) < 1e-9 ? 0 : signed(edge)}</i>}
      {cells.length > 0 && <ul aria-label={SCOPY.slice(k, step, list.length)}>{cells}</ul>}</div>);
  }
  return <div ref={box} className={`ms-field is-s${stage}${pick ? " has-pick" : ""}`}>
    <p className="ms-side">{SCOPY.above}</p>{rows}<p className="ms-side is-end">{SCOPY.below}</p>
    {tip && tip.coin === pick && <div className="ms-tip" role="status" style={{ left: tip.left, top: tip.top, width: tip.w }}>{reading}</div>}
  </div>;
}

// Named coins to pick from: logo, name, score.
function Names({ list, pick, onPick }) {
  return <div className="ms-names"><ul>{list.map(o => <li key={o.coin}><button type="button" aria-pressed={o.coin === pick} onClick={() => onPick(o.coin === pick ? "" : o.coin)}>
      <TokenLogo symbol={`${o.coin}/USDT`} size={20} /><span>{o.coin}</span><i>{o.z == null ? "–" : signed(o.z)}</i></button></li>)}</ul></div>;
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

const SHARES = [-95, -90, -80, -60, -40, -20, 0, 25, 50, 100, 200, 400, 900, 1900, 4900];      // ticks, in %
const spaced = (list, y, lo, hi, gap) => list.reduce((out, t) => { const q = y(t.v); if (t.v >= lo && t.v <= hi && out.every(o => Math.abs(o.y - q) >= gap)) out.push({ ...t, y: q }); return out; }, []);

// A log price by day with the trend line as it stood on the chosen day, and under it the gap between the two on every day
// (owner, 1 January 2027: "I want to see what was the gap in the past"). Drag either pane to choose the day.
function Trend({ series, ends, from, to, day, setDay, priced }) {
  const [box, W] = useWidth();
  const down = useRef(false);
  const P = 220, G0 = P + 22, G = 92, H = G0 + G + 26, L = 8, R = 52;
  const d0 = Math.max(from, series.first), n = to - d0;
  const x = d => L + ((d - d0) / n) * (W - L - R), at = d => series.log[d - series.first], end = d => ends[d - series.first];
  const all = [], gaps = [];
  for (let d = d0; d <= to; d++) { if (Number.isFinite(at(d))) all.push([d, at(d)]); if (end(d) != null) gaps.push([d, at(d) - end(d)]); }
  if (all.length < 2) return <div ref={box}><p className="ms-note">{SCOPY.noLine}</p></div>;
  const inside = day >= d0 && day <= to, has = inside && end(day) != null;
  let line = null;
  if (has) {
    const a = day - series.first - LINE + 1, [v, k] = fitLine(series.log.slice(a, a + LINE)), s = Math.max(d0, day - LINE + 1);
    line = { s, v0: v + k * (s - (day - LINE + 1)), v1: v + k * (LINE - 1) };
  }
  const lo = Math.min(...all.map(q => q[1]), line?.v0 ?? Infinity, line?.v1 ?? Infinity), hi = Math.max(...all.map(q => q[1]), line?.v0 ?? -Infinity, line?.v1 ?? -Infinity);
  const y = v => 12 + ((hi - v) / (hi - lo || 1)) * (P - 24);
  const glo = Math.min(-0.05, ...gaps.map(q => q[1])), ghi = Math.max(0.05, ...gaps.map(q => q[1]));
  const gy = v => G0 + ((ghi - v) / (ghi - glo)) * G;
  const marks = priced ? priceTicks(lo, hi).map(v => ({ v: Math.log(v), label: priceWords(v) })) : SHARES.map(t => ({ v: Math.log(1 + t / 100), label: versusNow(1 + t / 100) }));
  const ticks = spaced(marks, y, lo, hi, 26);
  const gapTicks = spaced([0, ...[...SHARES].filter(Boolean).sort((a, b) => Math.abs(b) - Math.abs(a))].map(t => ({ v: Math.log(1 + t / 100), t })), gy, glo, ghi, 20);
  const path = (list, f) => list.map(([d, v]) => `${x(d).toFixed(1)},${f(v).toFixed(1)}`).join("L");
  const move = e => { const b = e.currentTarget.getBoundingClientRect(); setDay(Math.max(d0, Math.min(to, Math.round(d0 + ((e.clientX - b.left - L) / (W - L - R)) * n)))); };
  const key = e => { const d = { ArrowLeft: -1, ArrowRight: 1, PageUp: -30, PageDown: 30 }[e.key]; if (d) { e.preventDefault(); setDay(Math.max(d0, Math.min(to, day + d))); } };
  const every = n < 200 ? 1 : n < 400 ? 2 : n < 800 ? 4 : 12;
  return <div ref={box}><svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} className="ms-time" tabIndex={0} role="slider" aria-label={SCOPY.gapTime}
    aria-valuemin={d0} aria-valuemax={to} aria-valuenow={day} aria-valuetext={`${dayDate(day)}${has ? `, ${SCOPY.fromLine(Math.exp(at(day) - end(day)) - 1)}` : ""}`} onKeyDown={key}
    onPointerDown={e => { down.current = true; e.currentTarget.setPointerCapture(e.pointerId); move(e); }} onPointerMove={e => down.current && move(e)}
    onPointerUp={() => { down.current = false; }} onPointerCancel={() => { down.current = false; }}>
    {ticks.map(t => <g key={t.label}><line className="mh-grid" x1={L} x2={W - R} y1={t.y} y2={t.y} /><text className="mh-tick" x={W - R + 6} y={t.y + 4}>{t.label}</text></g>)}
    {inside && <line className="ms-now is-dashed" x1={x(day)} x2={x(day)} y1={6} y2={G0 + G} />}
    <path className="ms-price" d={`M${path(all, y)}`} />
    {line && <line className="ms-fit" x1={x(line.s)} x2={x(day)} y1={y(line.v0)} y2={y(line.v1)} />}
    {line && <line className="ms-gap" x1={x(day)} x2={x(day)} y1={y(line.v1)} y2={y(at(day))} />}
    <text className="ms-word" x={L} y={G0 - 6}>{SCOPY.gapTime}</text>
    {gapTicks.map(t => <g key={t.t}><line className={t.t ? "mh-grid" : "mh-zero"} x1={L} x2={W - R} y1={t.y} y2={t.y} /><text className="mh-tick" x={W - R + 6} y={t.y + 4}>{t.t ? signed(t.t, 0) : 0}%</text></g>)}
    {gaps.length > 1 && <><path className="ms-gap-area" d={`M${x(gaps[0][0])},${gy(0)}L${path(gaps, gy)}L${x(gaps[gaps.length - 1][0])},${gy(0)}Z`} /><path className="ms-gap-line" d={`M${path(gaps, gy)}`} /></>}
    {has && <circle className="ms-gap-at" cx={x(day)} cy={gy(at(day) - end(day))} r={5} />}
    {monthTicks(d0, to, x, every, 18, W - R - 10).map(t => <text key={t.px} className="mh-tick" x={t.px} y={H - 5} textAnchor="middle">{t.label}</text>)}
  </svg></div>;
}

export default function MarketStages({ rows }) {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [range, setRange] = useState("1y");
  const [at, setAt] = useState(null);                 // a day number, or null for the latest
  const [pick, setPick] = useState("");
  const [find, setFind] = useState("");
  const [step] = useState(() => (typeof window !== "undefined" && window.innerWidth < 700 ? 0.5 : 0.25));
  const [closes, setCloses] = useState(null);
  const below = useRef(false);                        // the day is being changed from a chart under the coins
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
  // What the last chart draws: the chosen coin's log price, or the average coin's, with its trend line's place on each day.
  const series = useMemo(() => (!pick ? avg : closes?.closes?.length ? { first: closes.first, log: closes.closes.map(v => (v > 0 ? Math.log(v) : NaN)) } : null), [pick, avg, closes]);
  const ends = useMemo(() => (series ? trendEnds(series.log) : []), [series]);
  if (failed) return <p className="mh-muted">{SCOPY.failed}</p>;
  if (!data || !days.length) return <p className="mh-muted">{SCOPY.loading}</p>;

  const last = days.length - 1, i = at == null ? last : Math.max(0, Math.min(last, at - days[0].day)), day = days[i].day;
  const typical = days[i].median_z, stage = stages[i] ?? 0, all = scoresOn(data, day), k = day - data.first;
  const def = RANGES.find(r => r.key === range), from = def.days ? Math.max(0, last - def.days) : 0;
  const a = pick ? against(all, pick, typical) : null;
  const word = find.trim().toUpperCase();
  const choose = c => { setPick(c); setFind(""); };
  const scored = new Map(all.map(o => [o.coin, o.z]));
  const found = word ? data.coins.filter(c => c.includes(word)).sort((p, q) => q.startsWith(word) - p.startsWith(word) || p.localeCompare(q)).slice(0, FEW).map(coin => ({ coin, z: scored.get(coin) ?? null })) : null;
  const reading = !pick ? null : !a ? (day < data.first ? SCOPY.noScores(dayDate(data.first)) : SCOPY.noScore(pick))
    : <><b>{pick} {signed(a.z)}</b>, {SCOPY.compare(a)}.{a.top && SCOPY.trailed[stage] && <em>{SCOPY.trailed[stage]}</em>}</>;
  const words = SCOPY.summary(typical, stage, stageAge(stages, i));
  const changeRange = key => { setRange(key); const d = RANGES.find(r => r.key === key).days; if (d && i < last - d) setAt(null); };
  const setDay = d => { below.current = true; setAt(d >= days[last].day ? null : Math.max(days[0].day, d)); };
  const e = series ? day - series.first : -1, gap = series && ends[e] != null ? Math.exp(series.log[e] - ends[e]) - 1 : null;
  const score = pick ? a?.z : typical;
  return <div className="ms">
    <div className="ms-stage"><h2>{SCOPY.stages[stage]}</h2><Info title={SCOPY.stages[stage]} paras={SCOPY.pop.stage} /></div>
    <p className="ms-sum">{words[0]}<b>{words[1]}</b>{words[2]}</p>
    <ol className="ms-steps">{SCOPY.stages.map((s, n) => <li key={s} className={`is-s${n}${n === stage ? " is-on" : ""}`} aria-current={n === stage || undefined}>{s}</li>)}</ol>

    <div className="ms-bar">
      {pick ? <span className="ms-picked"><TokenLogo symbol={`${pick}/USDT`} size={22} /><b>{pick}</b><button type="button" className="mh-link" onClick={() => choose("")}>{SCOPY.clear}</button></span>
        : <input type="search" value={find} onChange={e => setFind(e.target.value)} placeholder={SCOPY.find} aria-label={SCOPY.find} autoComplete="off" autoCapitalize="characters" spellCheck={false} />}
      {found && (found.length ? <Names list={found} pick={pick} onPick={choose} /> : <p className="ms-names ms-note">{SCOPY.none}</p>)}
      <span className="ms-day">{dayDate(day)}{i < last && <button type="button" className="mh-link" onClick={() => setAt(null)}>{SCOPY.latest}</button>}</span>
    </div>

    <section><div className="ms-head"><h3>{SCOPY.coins}<Info title={SCOPY.coins} paras={SCOPY.pop.coins} /></h3></div>
      {all.length ? <Field all={all} typical={typical} stage={stage} pick={pick} onPick={choose} step={step} below={below} day={day}
        match={word ? c => c.includes(word) : null} reading={reading} /> : <p className="ms-note">{SCOPY.noCoins(dayDate(data.first))}</p>}
    </section>

    <section><div className="ms-head"><h3>{SCOPY.time}<Info title={SCOPY.time} paras={SCOPY.pop.time} /></h3><Tabs small label="Range" items={RANGES} value={range} onChange={changeRange} /></div>
      <Timeline days={days.map(r => r.day)} stages={stages} medians={days.map(r => r.median_z)} from={from} i={Math.max(from, i)} setI={n => setDay(days[n].day)} data={data} pick={pick} /></section>

    <section><div className="ms-head"><h3>{SCOPY.line(pick)}<Info title={SCOPY.line(pick)} paras={SCOPY.pop.line} /></h3>
      <Tabs small label="Range" items={RANGES} value={range} onChange={changeRange} /></div>
      <div className="ms-head"><span className="ms-key"><i className="is-price">{SCOPY.keys.price}</i><i className="is-line">{SCOPY.keys.line}</i><i className="is-gap">{SCOPY.keys.gap}</i></span></div>
      {pick && !closes ? <p className="ms-note ms-wait">{SCOPY.loading}</p> : !series ? <p className="ms-note">{SCOPY.failed}</p> : <>
        <p className="ms-read"><span>{dayDate(day)}</span>{gap == null ? <span>{SCOPY.noLine}</span> : <b>{SCOPY.fromLine(gap)}</b>}{score != null && <span>{SCOPY.score(score)}</span>}
          {i < last ? <button type="button" className="mh-link" onClick={() => setAt(null)}>{SCOPY.latest}</button> : <em>{SCOPY.drag}</em>}</p>
        <Trend series={series} ends={ends} from={days[from].day} to={days[last].day} day={day} setDay={setDay} priced={!!pick} /></>}
      {k >= 0 && data.below[k] != null && data.below[k] >= 0 && <p className="ms-facts"><span><b>{data.below[k]}%</b> {SCOPY.under}</span><span><b>{data.up[k]}%</b> {SCOPY.rising}</span></p>}
    </section>
  </div>;
}
