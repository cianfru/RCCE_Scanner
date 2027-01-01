import { useEffect, useLayoutEffect, useRef, useState } from "react";
import Tabs from "./Tabs.jsx";
import HelpTip from "./HelpTip.jsx";
import TokenLogo from "./TokenLogo.jsx";
import { apiJson } from "../edge.js";
import { pollWhileVisible } from "../utils/visiblePoll.js";
import { dayLabel, timeTicks, usd } from "../utils/cohorts.js";
import { change, coinRows, inRange, pct, share, signed } from "../utils/provenTraders.js";
import "./provenTraders.css";

const RANGES = [{ key: "1", label: "1D" }, { key: "7", label: "7D" }, { key: "30", label: "30D" }];
const MEASURES = [{ key: "traders", label: "Traders" }, { key: "dollars", label: "Dollars" }];
const when = ts => `${dayLabel(ts)} ${new Date(ts * 1000).toISOString().slice(11, 16)} UTC`;

// One bar, long from the left and short from the right, the middle marked.
function Split({ long, short }) {
  return <span className="pv-split" aria-hidden="true"><i className="pv-l" style={{ flexGrow: long }} /><i className="pv-s" style={{ flexGrow: short }} /></span>;
}

// Share long over time: one line, one axis, the half line marked.
function ShareChart({ points, measure }) {
  const box = useRef(null);
  const [W, setW] = useState(0);
  const [hover, setHover] = useState(null);
  useLayoutEffect(() => {
    const ro = new ResizeObserver(([e]) => setW(Math.round(e.contentRect.width)));
    ro.observe(box.current);
    return () => ro.disconnect();
  }, []);
  const k = measure === "dollars" ? 3 : 1;
  const pts = points.map(p => ({ ts: p[0], v: share(p[k], p[k + 1]), long: p[k], short: p[k + 1] })).filter(p => p.v != null);
  const phone = W < 560, plotH = phone ? 190 : 250, padL = 40, padR = 10, padT = 10, padB = 26, H = plotH + padT + padB;
  const t0 = pts[0]?.ts ?? 0, t1 = pts[pts.length - 1]?.ts ?? 1, plotW = Math.max(1, W - padL - padR);
  const x = t => padL + ((t - t0) / (t1 - t0 || 1)) * plotW, y = v => padT + (1 - v) * plotH;
  const at = hover ?? pts[pts.length - 1];
  const show = measure === "dollars" ? usd : String;
  const move = e => {
    const r = e.currentTarget.getBoundingClientRect(), t = t0 + ((e.clientX - r.left - padL) / plotW) * (t1 - t0);
    setHover(pts.reduce((b, p) => (Math.abs(p.ts - t) < Math.abs(b.ts - t) ? p : b), pts[0]));
  };
  return <div ref={box} className="pv-chart">
    {at && <p className="pv-readout"><b>{pct(at.v)} long</b><span>{show(at.long)} long, {show(at.short)} short</span><span>{when(at.ts)}</span></p>}
    {W > 0 && pts.length > 1 && <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Share long by ${measure}, over time`}
      onPointerMove={move} onPointerDown={move} onPointerLeave={() => setHover(null)}>
      {[0, 0.25, 0.5, 0.75, 1].map(v => <g key={v}><line className={v === 0.5 ? "pv-half" : "pv-grid"} x1={padL} x2={W - padR} y1={y(v)} y2={y(v)} />
        <text className="pv-tick" x={padL - 8} y={y(v) + 4} textAnchor="end">{pct(v)}</text></g>)}
      {timeTicks(t0, t1, Math.max(2, Math.floor(plotW / (phone ? 56 : 140)))).filter(t => x(t.ts) > padL + 16 && x(t.ts) < W - padR - 16)
        .map(t => <text key={t.ts} className="pv-tick" x={x(t.ts)} y={H - 6} textAnchor="middle">{t.label}</text>)}
      <path className="pv-line" d={pts.map((p, i) => `${i ? "L" : "M"}${x(p.ts).toFixed(1)},${y(p.v).toFixed(1)}`).join("")} />
      {hover && <line className="pv-cursor" x1={x(hover.ts)} x2={x(hover.ts)} y1={padT} y2={padT + plotH} />}
      <circle className="pv-dot" cx={x(at.ts)} cy={y(at.v)} r={4} />
    </svg>}
  </div>;
}

// How a steady list of large, proven Hyperliquid traders leans: the whole market, over time, and coin by coin.
// data: { as_of, traders, rebuilt_until, market: [reading], coins: { BTC: [reading] } } (utils/provenTraders.js)
export function ProvenTraders({ data }) {
  const [days, setDays] = useState("7");
  const [measure, setMeasure] = useState("traders");
  const [picked, setPicked] = useState("");
  const [all, setAll] = useState(false);
  const market = inRange(data.market, +days), now = data.market[data.market.length - 1];
  const was = change(market), rows = coinRows(data.coins, +days);
  const points = picked ? inRange(data.coins[picked], +days) : market;
  const shown = all ? rows : rows.slice(0, 12);
  const dollars = measure === "dollars";
  return <section className="pv">
    <header className="pv-head">
      <h2>Proven traders</h2>
      <HelpTip title="Proven traders" width={360}>
        <p>{data.traders} of Hyperliquid's most profitable accounts: $1M or more made all time, a $500K account, active this month. Market makers and accounts that trade almost non-stop are left out. The list is reviewed monthly, not daily.</p>
        <p>Only positions of $100K or more count. A short covered by the same coin held on Hyperliquid is left out.</p>
        <p>This shows how they are positioned. In our tests, no group of traders worked as a signal.</p>
      </HelpTip>
      <Tabs small label="Range" items={RANGES} value={days} onChange={setDays} />
    </header>

    <div className="pv-now">
      <div className="pv-ends"><span><b>{now[1]}</b> long</span><span><b>{now[2]}</b> short</span></div>
      <Split long={now[1]} short={now[2]} />
      <p className="pv-sub"><span>{now[1] + now[2]} of {data.traders} holding</span>{was && <span>{dayLabel(was.ts)}: {was.from[0]} long, {was.from[1]} short</span>}</p>
      <div className="pv-ends pv-small"><span><b>{usd(now[3])}</b> long</span><span><b>{usd(now[4])}</b> short</span></div>
      <Split long={now[3]} short={now[4]} />
    </div>

    <div className="pv-bar">
      <h3>{picked ? `${picked} share long` : "Share long"}
        {picked && <button type="button" className="pv-clear" onClick={() => setPicked("")}>Whole market</button>}</h3>
      {market[0]?.[0] <= data.rebuilt_until && <HelpTip title="Past readings" width={320}><p>Up to {dayLabel(data.rebuilt_until)}, rebuilt from the first list and its trades. These traders were picked knowing they did well, so the past looks better informed than it was.</p></HelpTip>}
      <Tabs small label="Measure" items={MEASURES} value={measure} onChange={setMeasure} />
    </div>
    <ShareChart points={points} measure={measure} />

    <div className="pv-bar"><h3>Coins</h3>
      <HelpTip title="Coins" width={320}><p>Traders long and short in each coin held by five or more of them. The last column is the change in traders long and in traders short over the range. Tap a coin to chart it.</p></HelpTip></div>
    <ul className="pv-coins">
      {shown.map(r => <li key={r.coin}><button type="button" aria-pressed={picked === r.coin} onClick={() => setPicked(p => (p === r.coin ? "" : r.coin))}>
        <span className="pv-coin"><TokenLogo symbol={`${r.coin}/USDT`} size={20} />{r.coin}</span>
        <span className="pv-num">{dollars ? usd(r.longUsd) : r.long}</span>
        <Split long={dollars ? r.longUsd : r.long} short={dollars ? r.shortUsd : r.short} />
        <span className="pv-num pv-right">{dollars ? usd(r.shortUsd) : r.short}</span>
        <span className="pv-delta">{signed(r.long - r.wasLong)} long<br />{signed(r.short - r.wasShort)} short</span>
      </button></li>)}
    </ul>
    {rows.length > 12 && <button type="button" className="pv-clear pv-more" onClick={() => setAll(a => !a)}>{all ? "Show fewer" : `Show all ${rows.length}`}</button>}
  </section>;
}

// The view: read once, then every 10 minutes while visible (a new reading comes once an hour).
export default function ProvenTradersView() {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    const load = () => apiJson("/api/proven-traders")
      .then(d => { if (alive) { setData(d); setFailed(false); } })
      .catch(() => { if (alive) setFailed(true); });
    load();
    const stop = pollWhileVisible(load, 600_000);
    return () => { alive = false; stop(); };
  }, []);
  if (data) return <ProvenTraders data={data} />;
  return <p className="pv-wait">{failed ? "No readings right now." : "Loading…"}</p>;
}
