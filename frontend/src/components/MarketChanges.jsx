import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import Tabs from "./Tabs.jsx";
import TokenLogo from "./TokenLogo.jsx";
import { Info } from "./MarketHistorySections.jsx";
import { EDGE, SCOPY, signed } from "../utils/marketStretch.js";
import { CCOPY, SPANS, measures, movers, stageChange } from "../utils/marketChanges.js";

// The market page's What changed tab (owner, 2 January 2027): what moved since yesterday and since last week. Then is a
// ring, now is a dot; prices are bars from the middle. Under them, the coins whose score moved most.

const at = (v, lo, hi) => Math.max(0, Math.min(100, (100 * (v - lo)) / (hi - lo)));

// From then (ring) to now (dot) on one line.
function FromTo({ was, now, lo, hi, tone = "", zero }) {
  const a = at(was, lo, hi), b = at(now, lo, hi);
  return <span className={`mc2-line ${tone}`} aria-hidden="true">
    {zero != null && <i className="mc2-zero" style={{ left: `${at(zero, lo, hi)}%` }} />}
    <i className="mc2-path" style={{ left: `${Math.min(a, b)}%`, width: `${Math.abs(a - b)}%` }} />
    <i className="mc2-was" style={{ left: `${a}%` }} /><i className="mc2-now" style={{ left: `${b}%` }} />
  </span>;
}

const toneOf = by => (by > 0 ? "is-up" : by < 0 ? "is-down" : "");

function Measure({ m, most }) {
  const w = Math.min(50, (50 * Math.abs(m.by)) / most);
  return <li title={CCOPY.dates(m)}>
    <span className="mc2-name">{CCOPY.names[m.key]}</span>
    {m.kind === "price"
      ? <span className={`mc2-line ${toneOf(m.by)}`} aria-hidden="true"><i className="mc2-zero" style={{ left: "50%" }} />
        <i className="mc2-move" style={{ left: `${m.by < 0 ? 50 - w : 50}%`, width: `${w}%` }} /></span>
      : <FromTo was={m.was} now={m.v} lo={m.lo} hi={m.hi} />}
    <b className={m.kind === "price" ? toneOf(m.by) : ""}>{CCOPY.value(m)}</b>
    <span className="mc2-then">{CCOPY.was(m)}</span>
  </li>;
}

function Coins({ title, list, tone }) {
  return <div className="mc2-coins"><h4>{title}</h4>
    {list.length ? <ul>{list.map(o => <li key={o.coin}><Link to={`/scanner/${encodeURIComponent(o.coin)}?market=perpetual&tf=1d`} aria-label={`${o.coin}, score ${signed(o.was)} to ${signed(o.z)}`}>
      <TokenLogo symbol={`${o.coin}/USDT`} size={20} /><span className="mc2-coin">{o.coin}</span>
      <FromTo was={o.was} now={o.z} lo={-EDGE} hi={EDGE} tone={tone} zero={0} />
      <b className={tone}>{signed(o.by)}</b></Link></li>)}</ul> : <p className="mh-muted">{CCOPY.none}</p>}
  </div>;
}

export default function MarketChanges({ rows, fearGreed, stretch }) {
  const [span, setSpan] = useState("1d");
  const days = SPANS.find(s => s.key === span).days;
  const ms = useMemo(() => measures({ rows, fearGreed, stretch, days }), [rows, fearGreed, stretch, days]);
  const stage = useMemo(() => stageChange(rows, days), [rows, days]);
  const mv = useMemo(() => movers(stretch, days), [stretch, days]);
  // Both prices on one scale, so a longer bar is a bigger move.
  const most = Math.max(1, ...ms.filter(m => m.kind === "price").map(m => Math.abs(m.by)));
  if (!ms.length) return <p className="mh-muted">{CCOPY.nothing}</p>;
  const moved = stage && stage.now !== stage.was;
  return <div className="mc2">
    <div className="mc2-head"><Tabs small label={CCOPY.span} items={SPANS} value={span} onChange={setSpan} /></div>
    {stage && <h2 className="mc2-stage">{moved && <><span>{SCOPY.stages[stage.was]}</span><i aria-label="to">→</i></>}{SCOPY.stages[stage.now]}
      {!moved && <em>no change</em>}<Info title={SCOPY.stages[stage.now]} paras={CCOPY.pop.market} /></h2>}
    <ul className="mc2-measures">{ms.map(m => <Measure key={m.key} m={m} most={most} />)}</ul>
    {mv && <section>
      <div className="ms-head"><h3>{CCOPY.coins}<Info title={CCOPY.coins} paras={CCOPY.pop.coins} /></h3></div>
      <div className="mc2-split" aria-hidden="true">{[["is-up", mv.up], ["", mv.level], ["is-down", mv.down]].map(([t, n], i) => n > 0 && <i key={i} className={t} style={{ flexGrow: n }} />)}</div>
      <p className="mc2-counts">{CCOPY.counts(mv).map((t, i) => <span key={t} className={["is-up", "", "is-down"][i]}>{t}</span>)}</p>
      <div className="mc2-two"><Coins title={CCOPY.up} list={mv.most} tone="is-up" /><Coins title={CCOPY.down} list={mv.least} tone="is-down" /></div>
    </section>}
  </div>;
}
