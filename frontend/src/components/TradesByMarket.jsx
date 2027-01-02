import { useEffect, useMemo, useState } from "react";
import HelpTip from "./HelpTip.jsx";
import { apiFetch } from "../edge.js";
import { fmtPnl } from "../utils/traderBoard.js";
import { MCOPY, marketRows } from "../utils/tradeMarket.js";

// Closed trades by where the market stood when each was opened: realised PnL and wins, long and short.
function Cell({ c, side }) {
  return <span className="tbm-cell" data-side={side}>
    {c ? <>
      <b className={c.up ? "tp-up" : c.pnl < 0 ? "tp-down" : ""}>{fmtPnl(c.pnl)}</b>
      <span className="tbm-bar"><i className={c.up ? "is-up" : "is-down"} style={{ width: `${c.width}%` }} /></span>
      <small>{MCOPY.won(c.wins, c.n)}</small>
    </> : <span className="tbm-none">—</span>}
  </span>;
}

export default function TradesByMarket({ data, heading: H = "h3" }) {
  const rows = useMemo(() => marketRows(data), [data]);
  if (!rows) return null;
  return <section className="tbm">
    <div className="tbm-row tbm-head">
      <H>{MCOPY.title}<HelpTip title={MCOPY.title} width={360}>{MCOPY.info.map(p => <p key={p}>{p}</p>)}</HelpTip></H>
      <span>{MCOPY.long}</span><span>{MCOPY.short}</span>
    </div>
    {rows.map(r => <div key={r.key} className={`tbm-row${r.key === "broad_on" ? " tbm-split" : ""}`}>
      <span className="tbm-label">{r.label}</span><Cell c={r.long} side={MCOPY.long} /><Cell c={r.short} side={MCOPY.short} />
    </div>)}
  </section>;
}

// The same panel for one wallet, read once when it is shown. Nothing is drawn while loading or if the read fails.
export function WalletTradesByMarket({ address, heading }) {
  const [got, setGot] = useState({ address: null, data: null });
  useEffect(() => {
    if (!address) return undefined;
    let cancelled = false;
    apiFetch(`/api/traders/${address}/history?limit=1`).then(r => (r.ok ? r.json() : null))
      .then(d => { if (!cancelled) setGot({ address, data: d?.by_market || null }); }).catch(() => {});
    return () => { cancelled = true; };
  }, [address]);
  return got.address === address ? <TradesByMarket data={got.data} heading={heading} /> : null;
}
