import Tabs from "./Tabs.jsx";
import CohortsView from "./CohortsView.jsx";
import ProvenTradersView from "./ProvenTraders.jsx";
import PositioningView from "./PositioningView.jsx";
import FollowingView from "./FollowingView.jsx";
import TraderSummary from "./TraderSummary.jsx";
import HelpTip from "./HelpTip.jsx";
import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { createPortal } from "react-dom";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import TraderLeaderboard, { WindowSwitch } from "./TraderLeaderboard.jsx";
import { profilePath, WINDOW_KEYS } from "../utils/traderBoard.js";
import TokenLogo from "./TokenLogo.jsx";
import EquityChart from "./EquityChart.jsx";
import WalletTag, { WalletAvatar } from "./WalletTag.jsx";
import useFollowed from "../hooks/useFollowed.js";
import { T } from "../theme.js";
import GlassCard from "./GlassCard.jsx";
import { TableSkeleton } from "./Skeleton.jsx";
import { MIN_WALLETS, fmtUsd as fmt$, fmtSignedUsd, fmtSignedPct, cohortFields, trendCounts } from "../utils/hyperlens.js";
import { SUMMARY_MIN, summaryRows, sideCounts } from "../utils/traderSummary.js";
import { codename, nameIn, shortAddr, viewNames } from "../utils/walletName.js";
import { pollWhileVisible } from "../utils/visiblePoll.js";
import { apiFetch } from "../edge.js";
import AsOf from "./AsOf.jsx";
import { groupDefinitions } from "../utils/traderGroups.js";

const API = import.meta.env.VITE_API_URL || "http://localhost:8000";

// ─── HELPERS ─────────────────────────────────────────────────────────────────

const fmtLev = (x) => {
  if (x == null || isNaN(x)) return "--";
  return `${Number(x).toFixed(1)}x`;
};

// Logo key for a Hyperliquid coin name; HIP-3 names ("xyz:TSLA") drop the dex prefix.
const logoKey = (coin) => `${String(coin || "").split(":").pop()}/USDT`;

// "26 Sep": fixed English month names (en-GB would write "26 Sept").
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const shortDate = (tSec) => { const d = new Date(tSec * 1000); return `${d.getDate()} ${MONTHS[d.getMonth()]}`; };

const trendColor = (trend) =>
  trend === "BULLISH" ? T.green :
  trend === "BEARISH" ? T.red : T.text4;

const pctColor = (pct, invert = false) => {
  if (pct == null) return T.text4;
  const v = invert ? -pct : pct;
  if (v > 50) return T.green;
  if (v > 25) return T.yellow;
  return T.red;
};

const levColor = (lev) => {
  if (lev == null) return T.text4;
  if (lev < 5) return T.green;
  if (lev <= 15) return T.yellow;
  return T.red;
};

const riskColor = (score) => {
  if (score == null) return T.text4;
  if (score < 30) return T.green;
  if (score <= 60) return T.yellow;
  return T.red;
};

// ─── MODAL OVERLAY ───────────────────────────────────────────────────────────

// The portal lands outside App's .reflex-terminal wrapper, so it is wrapped again
// here to pick up the terminal rules (flat .terminal-status, font reset).
function ModalOverlay({ children, onClose, label }) {
  const dialogRef = useRef(null);
  useEffect(() => {
    const onKey = (e) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  // Move focus into the dialog on open and hand it back on close.
  useEffect(() => {
    const opener = document.activeElement;
    dialogRef.current?.focus();
    return () => opener?.focus?.();
  }, []);
  return createPortal(
    <div className="reflex-terminal"><div
      ref={dialogRef} tabIndex={-1}
      role="dialog" aria-modal="true" aria-label={label}
      className="hl-modal"
      onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}
      style={{
        position: "fixed", top: 0, left: 0, right: 0, bottom: 0, zIndex: 9999,
        background: "rgba(0,0,0,0.55)", backdropFilter: "blur(12px)",
        WebkitBackdropFilter: "blur(12px)",
        display: "flex", alignItems: "center", justifyContent: "center",
        padding: 20, outline: "none",
      }}
    >
      {/* Below 768px the dialog is a full-screen sheet with one scroll (terminal.css .hl-modal). */}
      <div className="hl-modal-sheet" style={{
        width: "100%", maxWidth: 900, maxHeight: "88vh",
        overflowY: "auto",
      }}>
        {children}
      </div>
    </div></div>,
    document.body
  );
}

// Keyboard access for clickable rows: focusable, Enter or Space activates.
const keyActivate = (fn) => ({
  tabIndex: 0,
  onKeyDown: (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fn(); }
  },
});

// ─── SVG: LEVERAGE GAUGE ────────────────────────────────────────────────────

function LeverageGauge({ value, size = 64 }) {
  const v = value ?? 0;
  const cx = size / 2;
  const arcTop = 4;
  const r = size / 2 - 6;
  const cy = arcTop + r;  // Center of the arc semicircle
  const startAngle = Math.PI;
  const maxAngle = Math.PI;
  const maxLev = 50;
  const clamped = Math.min(v, maxLev);
  const ratio = clamped / maxLev;
  const needleAngle = startAngle + ratio * maxAngle;

  const arcPath = (from, to) => {
    const a1 = startAngle + (from / maxLev) * maxAngle;
    const a2 = startAngle + (to / maxLev) * maxAngle;
    const x1 = cx + r * Math.cos(a1);
    const y1 = cy + r * Math.sin(a1);
    const x2 = cx + r * Math.cos(a2);
    const y2 = cy + r * Math.sin(a2);
    const large = (a2 - a1) > Math.PI ? 1 : 0;
    return `M${x1.toFixed(1)},${y1.toFixed(1)} A${r},${r} 0 ${large} 1 ${x2.toFixed(1)},${y2.toFixed(1)}`;
  };

  const needleLen = r - 6;
  const nx = cx + needleLen * Math.cos(needleAngle);
  const ny = cy + needleLen * Math.sin(needleAngle);
  const svgH = cy + 16;

  return (
    <svg width={size} height={svgH} viewBox={`0 0 ${size} ${svgH}`}>
      <path d={arcPath(0, 5)} fill="none" stroke={T.green} strokeWidth="3" strokeLinecap="round" opacity="0.6" />
      <path d={arcPath(5, 15)} fill="none" stroke={T.yellow} strokeWidth="3" strokeLinecap="round" opacity="0.6" />
      <path d={arcPath(15, 50)} fill="none" stroke={T.red} strokeWidth="3" strokeLinecap="round" opacity="0.6" />
      <line x1={cx} y1={cy} x2={nx.toFixed(1)} y2={ny.toFixed(1)}
        stroke={levColor(v)} strokeWidth="1.5" strokeLinecap="round" />
      <circle cx={cx} cy={cy} r="2.5" fill={levColor(v)} />
      <text x={cx} y={cy + 14} textAnchor="middle" fill={T.text1}
        fontFamily={T.mono} fontSize="12" fontWeight="700">
        {fmtLev(v)}
      </text>
    </svg>
  );
}

// ─── RISK BADGE ──────────────────────────────────────────────────────────────

function RiskBadge({ score }) {
  if (score == null) return null;
  const color = riskColor(score);
  return (
    <span className="terminal-status"
      title="Risk 0 to 100 from open positions: average leverage (up to 40), closeness to liquidation (up to 30) and share in the largest position (up to 30). Higher is riskier."
      style={{
      fontFamily: T.mono, fontSize: T.textSm, fontWeight: 700,
      color, letterSpacing: "0.04em",
    }}>
      RISK {Math.round(score)}
    </span>
  );
}

// ─── NOTIONAL BAR ───────────────────────────────────────────────────────────

function NotionalBar({ long_notional, short_notional, maxNotional }) {
  const total = (long_notional || 0) + (short_notional || 0);
  if (total === 0 || !maxNotional) return <span style={{ color: T.text4, fontFamily: T.mono, fontSize: 12 }}>--</span>;
  const pct = Math.min((total / maxNotional) * 100, 100);
  const longPct = total > 0 ? (long_notional / total) * 100 : 0;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 70 }}>
      <div style={{
        width: "100%", height: 4, borderRadius: 2,
        background: T.overlay06, overflow: "hidden",
        display: "flex",
      }}>
        <div style={{ width: `${longPct * pct / 100}%`, height: "100%", background: T.green, transition: "width 0.3s" }} />
        <div style={{ width: `${(100 - longPct) * pct / 100}%`, height: "100%", background: T.red, transition: "width 0.3s" }} />
      </div>
      <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text3, textAlign: "center" }}>
        {fmt$(total)}
      </span>
    </div>
  );
}

// ─── SORTABLE TABLE HEADER ──────────────────────────────────────────────────

// A real button inside the header cell (keyboard and screen readers), styled to look
// exactly like today's uppercase header text; the padding around it sorts too.
function SortTh({ label, sortKey, currentKey, asc, onSort, align = "right", w, title }) {
  const active = currentKey === sortKey;
  return (
    <th
      title={title}
      aria-sort={sortKey ? (active ? (asc ? "ascending" : "descending") : "none") : undefined}
      onClick={sortKey ? (e) => { if (e.target === e.currentTarget) onSort(sortKey); } : undefined}
      style={{
        padding: "12px 12px", textAlign: align,
        fontFamily: T.font, fontSize: T.textBase, fontWeight: 700,
        color: active ? T.accent : T.text3,
        letterSpacing: "0.08em", textTransform: "uppercase",
        cursor: sortKey ? "pointer" : "default",
        borderBottom: `2px solid ${T.border}`,
        whiteSpace: "nowrap", minWidth: w,
        userSelect: "none",
        transition: "color 0.2s",
      }}
    >
      {sortKey
        ? <button type="button" className="table-sort hl-sort" onClick={() => onSort(sortKey)}>{label}{active && (asc ? " \u25B2" : " \u25BC")}</button>
        : label}
    </th>
  );
}

// ─── LEAN BAR (the Lean view's diverging bar) ────────────────────────────────

// Size-weighted lean, -1..+1, drawn from the centre: faint marks at ±15% (past them the
// trend reads bullish or bearish), a stronger centre line. The Lean view draws it full
// width; the Consensus table draws the same bar at 48px, where minPx keeps a small
// lean visible as a stub past the centre line.
// compact (the Consensus mini bar): the ±15% neutral zone is one faint band instead of two
// marks, so a small bar never reads as three hairlines.
function LeanBar({ lean, color, height = 8, width, title, minPx = 0, compact = false }) {
  const w = lean == null ? 0 : Math.min(Math.abs(lean), 1) * 50;
  const fillW = minPx && lean ? `max(${w}%, ${minPx}px)` : `${w}%`;
  const ext = height >= 8 ? 2 : 1;
  return (
    <div title={title} aria-hidden={title ? undefined : true}
      style={{ position: "relative", height, width, flexShrink: width ? 0 : undefined, background: T.overlay04 }}>
      {compact
        ? <div style={{ position: "absolute", top: 0, bottom: 0, left: "42.5%", width: "15%", background: T.overlay06 }} />
        : <>
          <div style={{ position: "absolute", top: 0, bottom: 0, left: "42.5%", width: 1, background: T.overlay15 }} />
          <div style={{ position: "absolute", top: 0, bottom: 0, left: "57.5%", width: 1, background: T.overlay15 }} />
        </>}
      <div style={{ position: "absolute", top: -ext, bottom: -ext, left: "50%", width: 1, background: T.overlay30 }} />
      {lean != null && (
        <div style={{
          position: "absolute", top: 0, bottom: 0,
          left: lean >= 0 ? "50%" : `calc(50% - ${fillW})`, width: fillW,
          background: color, transition: "width 0.3s ease",
        }} />
      )}
    </div>
  );
}

// ─── CONSENSUS BAR ───────────────────────────────────────────────────────────

function ConsensusBar({ long_count, short_count, lean, trend }) {
  const total = long_count + short_count;
  if (total === 0) return <span style={{ color: T.text4 }}>--</span>;
  const thin = trend === "THIN";
  const longPct = (long_count / total) * 100;
  const shortPct = (short_count / total) * 100;

  return (
    <div style={{ display: "flex", alignItems: "center", gap: 6, width: "100%", minWidth: 80 }}>
      <div style={{
        flex: 1, height: 6, borderRadius: 3,
        background: T.overlay06, overflow: "hidden", display: "flex",
      }}>
        <div style={{
          width: `${longPct}%`, height: "100%",
          background: `linear-gradient(90deg, ${T.green}90, ${T.green})`,
          borderRadius: "3px 0 0 3px", transition: "width 0.4s ease",
        }} />
        <div style={{
          width: `${shortPct}%`, height: "100%",
          background: `linear-gradient(90deg, ${T.red}, ${T.red}90)`,
          borderRadius: "0 3px 3px 0", transition: "width 0.4s ease",
        }} />
      </div>
      <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text4, whiteSpace: "nowrap", minWidth: 34, textAlign: "right" }}>
        {long_count}/{short_count}
      </span>
      {/* Size lean: the Lean view's bar at 48px, so wallet count and dollars read side by side */}
      <span style={{ width: 4, flexShrink: 0 }} />
      <LeanBar width="clamp(48px, 28%, 96px)" height={8} minPx={3} compact lean={thin ? null : lean} color={trendColor(trend)}
        title={thin || lean == null
          ? `Size lean: fewer than ${MIN_WALLETS} wallets, not drawn`
          : `Size lean ${fmtSignedPct(lean * 100)} (long minus short dollars, blended with the wallet count). Past the marks at ±15% the trend reads bullish or bearish.`} />
    </div>
  );
}

// ─── CONSENSUS TABLE (enhanced) ─────────────────────────────────────────────

const NET_TITLE = "Long minus short wallets, as a share of positioned wallets. The trend weighs position size, so the two can point in different directions.";

// Rows with fewer than MIN_WALLETS positioned wallets get no trend.
function TrendCell({ trend }) {
  if (trend === "THIN") {
    return (
      <span title={`Fewer than ${MIN_WALLETS} wallets hold a position, so no trend is shown`}
        style={{ fontFamily: T.font, fontSize: T.textXs, color: T.text4, whiteSpace: "nowrap" }}>
        Too few wallets
      </span>
    );
  }
  return (
    <span className="terminal-status" style={{
      fontFamily: T.mono, fontSize: T.textBase, fontWeight: 700,
      color: trendColor(trend), letterSpacing: "0.06em",
    }}>
      {trend}
    </span>
  );
}

function ConsensusTable({ consensus, filter, onSymbolClick, isMobile, cohort }) {
  const [sortKey, setSortKey] = useState("positioned");
  const [sortAsc, setSortAsc] = useState(false);

  // Average leverage exists only for all wallets, so it is hidden while a
  // cohort is selected.
  const allWallets = cohort === "all";

  const maxNotional = useMemo(() => {
    return Math.max(...consensus.map(c => {
      const f = cohortFields(c, cohort);
      return f.long_notional + f.short_notional;
    }), 1);
  }, [consensus, cohort]);

  const filtered = useMemo(() => {
    let items = [...consensus];
    if (filter) {
      const q = filter.toUpperCase();
      items = items.filter(c => c.symbol.includes(q));
    }
    // A hidden column cannot be the sort key.
    const key = !allWallets && sortKey === "leverage" ? "positioned" : sortKey;
    items.sort((a, b) => {
      const aF = cohortFields(a, cohort);
      const bF = cohortFields(b, cohort);
      let va, vb;
      switch (key) {
        case "symbol": va = a.symbol; vb = b.symbol; return sortAsc ? va.localeCompare(vb) : vb.localeCompare(va);
        case "trend": va = aF.trend; vb = bF.trend; return sortAsc ? va.localeCompare(vb) : vb.localeCompare(va);
        case "notional": va = aF.long_notional + aF.short_notional; vb = bF.long_notional + bF.short_notional; break;
        case "net": va = aF.net_wallets; vb = bF.net_wallets; break;
        case "leverage": va = a.avg_leverage || 0; vb = b.avg_leverage || 0; break;
        default: va = aF.positioned; vb = bF.positioned;
      }
      return sortAsc ? va - vb : vb - va;
    });
    return items;
  }, [consensus, filter, sortKey, sortAsc, cohort, allWallets]);

  const handleSort = (key) => {
    if (sortKey === key) setSortAsc(!sortAsc);
    else { setSortKey(key); setSortAsc(false); }
  };

  const netColor = (v) => v > 0.1 ? T.green : v < -0.1 ? T.red : T.text3;

  return (
    <div style={{ overflowX: "auto" }}>
      <table style={{ width: "100%", borderCollapse: "collapse" }}>
        <thead>
          <tr>
            <SortTh label="SYMBOL" sortKey="symbol" currentKey={sortKey} asc={sortAsc} onSort={handleSort} align="left" w={70} />
            <SortTh label="TREND BY SIZE" sortKey="trend" currentKey={sortKey} asc={sortAsc} onSort={handleSort} align={isMobile ? "right" : "center"} w={96} />
            {!isMobile && (
              <>
                <SortTh label="WALLETS" sortKey="positioned" currentKey={sortKey} asc={sortAsc} onSort={handleSort} align="center" w={56} />
                <th style={{ padding: "12px 12px", fontFamily: T.font, fontSize: T.textBase, fontWeight: 700, color: T.text3, letterSpacing: "0.08em", textTransform: "uppercase", borderBottom: `2px solid ${T.border}`, minWidth: 190 }} title="Wallet count, long versus short. The small bar after it is the size lean from the Lean view: the trend column weighs position size, so the two can point in different directions."><span className="hl-ls-head"><span>WALLETS L / S</span><span className="hl-ls-lean">SIZE LEAN</span></span></th>
                <SortTh label="NET WALLETS" title={NET_TITLE} sortKey="net" currentKey={sortKey} asc={sortAsc} onSort={handleSort} align="center" w={48} />
                {allWallets && <SortTh label="AVG LEV" sortKey="leverage" currentKey={sortKey} asc={sortAsc} onSort={handleSort} align="center" w={60} />}
                <SortTh label="NOTIONAL" sortKey="notional" currentKey={sortKey} asc={sortAsc} onSort={handleSort} align="center" w={90} />
              </>
            )}
          </tr>
        </thead>
        <tbody>
          {filtered.map((c, idx) => {
            const cf = cohortFields(c, cohort);
            const stripeBg = idx % 2 === 1 ? T.overlay02 : "transparent";
            return (
              <tr
                key={c.symbol}
                onClick={() => onSymbolClick?.(c.symbol)}
                {...keyActivate(() => onSymbolClick?.(c.symbol))}
                style={{ cursor: "pointer", transition: "background 0.2s ease", borderBottom: `1px solid ${T.overlay04}`, background: stripeBg }}
                onMouseEnter={e => e.currentTarget.style.background = T.overlay06}
                onMouseLeave={e => e.currentTarget.style.background = stripeBg}
              >
                <td style={{ padding: "10px 12px" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, fontFamily: T.mono, fontSize: T.textMd, fontWeight: 700, color: T.text1 }}>
                    <TokenLogo symbol={logoKey(c.symbol)} size={20} />
                    {c.symbol}
                  </div>
                  {/* Mobile: the wallet figures sit under the symbol instead of in off-screen columns */}
                  {isMobile && (
                    <div className="hl-subline" title={NET_TITLE} style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text3, marginTop: 2 }}>
                      {/* Each reading stays whole; a wrap never leaves a separator at a line end. */}
                      <span>L/S {cf.long_count}/{cf.short_count}</span><span>net {fmtSignedPct(cf.net_wallets * 100)}</span><span>{cf.positioned} wallets</span>
                    </div>
                  )}
                </td>
                <td style={{ padding: "10px 12px", textAlign: isMobile ? "right" : "center" }}>
                  <TrendCell trend={cf.trend} />
                </td>
                {!isMobile && (
                  <>
                    <td style={{ padding: "10px 12px", textAlign: "center", fontFamily: T.mono, fontSize: T.textMd, fontWeight: 700, color: T.text1 }}>
                      {cf.positioned}
                    </td>
                    <td style={{ padding: "10px 12px" }}>
                      <ConsensusBar long_count={cf.long_count} short_count={cf.short_count} lean={cf.lean} trend={cf.trend} />
                    </td>
                    <td style={{
                      padding: "10px 12px", textAlign: "center",
                      fontFamily: T.mono, fontSize: T.textMd, fontWeight: 700,
                      color: netColor(cf.net_wallets),
                    }}>
                      {fmtSignedPct(cf.net_wallets * 100)}
                    </td>
                    {allWallets && (
                      <td style={{
                        padding: "10px 12px", textAlign: "center",
                        fontFamily: T.mono, fontSize: T.textBase, fontWeight: 600,
                        color: levColor(c.avg_leverage),
                      }}>
                        {c.avg_leverage ? fmtLev(c.avg_leverage) : "--"}
                      </td>
                    )}
                    <td style={{ padding: "10px 12px" }}>
                      <NotionalBar long_notional={cf.long_notional} short_notional={cf.short_notional} maxNotional={maxNotional} />
                    </td>
                  </>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
      {filtered.length === 0 && (
        <div style={{ padding: 24, textAlign: "center", fontFamily: T.mono, fontSize: 13, color: T.text4 }}>
          {filter ? "No matching symbols" : "Waiting for first poll..."}
        </div>
      )}
    </div>
  );
}

// ─── LEAN BY SIZE (view key "heatmap") ──────────────────────────────────────

// One diverging bar per symbol: the size-weighted lean the Consensus trend comes
// from (a trend needs more than 15% either way), so the two views cannot disagree.
function HeatmapGrid({ consensus, onSymbolClick, cohort, isMobile }) {
  const { rows, thin } = useMemo(() => {
    const rows = [];
    let thin = 0;
    for (const c of consensus) {
      const f = cohortFields(c, cohort);
      if (f.positioned === 0) continue;
      if (f.trend === "THIN") { thin += 1; continue; }
      if (f.lean == null) continue;
      rows.push({ symbol: c.symbol, ...f });
    }
    rows.sort((a, b) => b.lean - a.lean);
    return { rows, thin };
  }, [consensus, cohort]);

  if (rows.length === 0) {
    return (
      <div style={{ padding: 40, textAlign: "center", fontFamily: T.mono, fontSize: 13, color: T.text4 }}>
        {thin > 0 ? `No symbol has ${MIN_WALLETS} or more wallets positioned yet.` : "Waiting for consensus data..."}
      </div>
    );
  }

  const grid = {
    // Phones keep the bar at today's width: a narrower symbol column with a 16px logo.
    display: "grid", gridTemplateColumns: isMobile ? "80px minmax(0, 1fr) 44px 48px" : "100px minmax(0, 1fr) 52px 56px",
    gap: isMobile ? 8 : 10, alignItems: "center", padding: "0 12px", minWidth: 320,
  };
  const head = { fontFamily: T.font, fontSize: T.textXs, fontWeight: 700, color: T.text3, letterSpacing: "0.08em", textTransform: "uppercase" };

  return (
    <div style={{ overflowX: "auto", padding: "10px 0" }}>
      <div style={{ ...grid, marginBottom: 6 }}>
        <span style={head}>Symbol</span>
        <span style={{ ...head, display: "flex", justifyContent: "space-between" }}
          title="Long minus short notional, blended with the wallet count the same way as the Consensus trend. Past 15% either way (the faint marks) the trend reads bullish or bearish.">
          {isMobile ? <><span>{"←"} Short</span><span>Long {"→"}</span></> : <><span>More short</span><span>More long</span></>}
        </span>
        <span style={{ ...head, textAlign: "right" }}>Lean</span>
        <span style={{ ...head, textAlign: "right" }}>Wallets</span>
      </div>
      {rows.map((r) => {
        const color = trendColor(r.trend);
        return (
          <div
            key={r.symbol}
            onClick={() => onSymbolClick?.(r.symbol)}
            {...keyActivate(() => onSymbolClick?.(r.symbol))}
            style={{ ...grid, paddingTop: 6, paddingBottom: 6, cursor: "pointer", transition: "background 0.15s" }}
            onMouseEnter={e => e.currentTarget.style.background = T.overlay04}
            onMouseLeave={e => e.currentTarget.style.background = "transparent"}
          >
            <span style={{ display: "flex", alignItems: "center", gap: isMobile ? 6 : 8, minWidth: 0, fontFamily: T.mono, fontSize: T.textBase, fontWeight: 700, color: T.text1 }}>
              <TokenLogo symbol={logoKey(r.symbol)} size={isMobile ? 16 : 20} />
              <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{r.symbol}</span>
            </span>
            <LeanBar lean={r.lean} color={color} />
            <span style={{ fontFamily: T.mono, fontSize: T.textSm, fontWeight: 700, color, textAlign: "right" }}>
              {fmtSignedPct(r.lean * 100)}
            </span>
            <span style={{ fontFamily: T.mono, fontSize: T.textSm, color: T.text3, textAlign: "right" }}>{r.positioned}</span>
          </div>
        );
      })}
      {thin > 0 && (
        <div style={{ padding: "10px 12px 0", fontFamily: T.font, fontSize: T.textXs, color: T.text4 }}>
          {thin} symbol{thin !== 1 ? "s" : ""} with fewer than {MIN_WALLETS} wallets positioned {thin !== 1 ? "are" : "is"} not shown.
        </div>
      )}
    </div>
  );
}

// ─── BIAS GAUGE (like HyperTracker "Perp Bias") ────────────────────────────

function BiasGauge({ positions }) {
  if (!positions || positions.length === 0) return null;
  const longVal = positions.filter(p => p.side === "LONG").reduce((s, p) => s + (p.size_usd || 0), 0);
  const shortVal = positions.filter(p => p.side === "SHORT").reduce((s, p) => s + (p.size_usd || 0), 0);
  const total = longVal + shortVal;
  if (total === 0) return null;
  const ratio = (longVal - shortVal) / total; // -1 to +1

  const biasLabel = ratio > 0.6 ? "Very Bullish" : ratio > 0.2 ? "Bullish" :
    ratio < -0.6 ? "Very Bearish" : ratio < -0.2 ? "Bearish" : "Neutral";
  const biasColor = ratio > 0.2 ? T.green : ratio < -0.2 ? T.red : T.text4;

  return (
    <div style={{
      padding: "8px 12px", borderTop: `1px solid ${T.overlay10}`,
      display: "flex", flexDirection: "column", alignItems: "center", gap: 4,
      minWidth: 110,
    }}>
      <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text4, letterSpacing: "0.06em" }}>PERP BIAS</span>
      <span style={{ fontFamily: T.mono, fontSize: 14, fontWeight: 700, color: biasColor, fontStyle: "italic" }}>
        {biasLabel}
      </span>
      {/* Mini long/short bar */}
      <div style={{ width: 90, height: 4, borderRadius: 2, background: T.overlay06, overflow: "hidden", display: "flex" }}>
        <div style={{ width: `${(longVal / total) * 100}%`, height: "100%", background: T.green }} />
        <div style={{ width: `${(shortVal / total) * 100}%`, height: "100%", background: T.red }} />
      </div>
      <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text4 }}>
        L {fmt$(longVal)} / S {fmt$(shortVal)}
      </span>
    </div>
  );
}

// ─── DIST TO LIQ BAR (colored progress bar like HyperTracker) ──────────────

function LiqDistBar({ pct }) {
  if (pct == null || pct <= 0) return <span style={{ fontFamily: T.mono, fontSize: 12, color: T.text4 }}>--</span>;
  const clamped = Math.min(pct, 100);
  const color = clamped > 50 ? T.green : clamped > 25 ? T.yellow : T.red;
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 4, minWidth: 80 }}>
      <span style={{ fontFamily: T.mono, fontSize: T.textXs, fontWeight: 600, color, minWidth: 32, textAlign: "right" }}>
        {clamped.toFixed(0)}%
      </span>
      <div style={{ flex: 1, height: 4, borderRadius: 2, background: T.overlay06, overflow: "hidden", minWidth: 40 }}>
        <div style={{
          width: `${clamped}%`, height: "100%", borderRadius: 2,
          background: color, transition: "width 0.3s",
        }} />
      </div>
    </div>
  );
}

// ─── WALLET TAGS (account size) ─────────────────────────────────────────────

function WalletTags({ data }) {
  const tags = [];
  const av = data.account_value || 0;
  if (av >= 10e6) tags.push({ label: "$10M+ account", color: T.text2 });
  else if (av >= 1e6) tags.push({ label: "$1M+ account", color: T.text2 });
  else if (av >= 100e3) tags.push({ label: "$100K+ account", color: T.text2 });
  if (tags.length === 0) return null;
  return (
    <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
      {tags.map(t => (
        <span key={t.label} style={{ fontFamily: T.mono, fontSize: T.textXs, fontWeight: 600, color: t.color }}>
          {t.label}
        </span>
      ))}
    </div>
  );
}

// LONG / SHORT tag used in the wallet modal's rows.
function SideTag({ side, pad = "2px 7px" }) {
  const color = side === "LONG" ? T.green : T.red;
  return (
    <span style={{
      fontFamily: T.mono, fontSize: 12, fontWeight: 700,
      padding: pad, borderRadius: 3,
      color, background: `${color}15`,
    }}>
      {side}
    </span>
  );
}

// Phone: one position or trade as two lines (coin, side, value and P&L; then the detail),
// so the sheet scrolls in one direction only.
function PhoneRow({ children, stripe }) {
  return (
    <div style={{ padding: "10px 12px", borderBottom: `1px solid ${T.overlay06}`, background: stripe ? T.overlay02 : "transparent", display: "flex", flexDirection: "column", gap: 4 }}>
      {children}
    </div>
  );
}
const phoneLine = { display: "flex", alignItems: "center", gap: 8, minWidth: 0 };

// ─── WALLET PROFILE MODAL (HyperTracker-style layout) ──────────────────────

function WalletDetail({ address, onClose, isMobile }) {
  const [data, setData] = useState(null);
  const [trades, setTrades] = useState([]);
  const [loading, setLoading] = useState(true);
  const [activeSection, setActiveSection] = useState("positions");
  const [copied, setCopied] = useState(false);
  // The same followed list the Following tab and the Telegram alerts read.
  const { followed, toggle } = useFollowed();
  const isFollowing = followed.has(String(address).toLowerCase());
  const [followBusy, setFollowBusy] = useState(false);
  const [followFailed, setFollowFailed] = useState(false);

  const toggleFollow = async () => {
    if (followBusy) return;
    setFollowBusy(true);
    setFollowFailed(false);
    const ok = await toggle(address);
    setFollowBusy(false);
    if (!ok) {
      setFollowFailed(true);
      setTimeout(() => setFollowFailed(false), 2500);
    }
  };

  useEffect(() => {
    setLoading(true);
    Promise.all([
      fetch(`${API}/api/hyperlens/wallet/${address}`).then(r => r.json()),
      fetch(`${API}/api/hyperlens/wallet/${address}/trades?limit=100`).then(r => r.json()),
    ])
      .then(([profile, tradeRes]) => {
        setData(profile);
        setTrades(tradeRes.trades || []);
        setLoading(false);
      })
      .catch(() => setLoading(false));
  }, [address]);

  if (loading) {
    return (
      <GlassCard style={{ padding: 20 }}>
        <div style={{ fontFamily: T.mono, fontSize: 13, color: T.text4, textAlign: "center" }}>Loading wallet profile...</div>
      </GlassCard>
    );
  }

  if (!data) {
    return (
      <GlassCard style={{ padding: 20 }}>
        <div style={{ fontFamily: T.mono, fontSize: 13, color: T.text4, textAlign: "center" }}>Wallet not found</div>
      </GlassCard>
    );
  }

  const s = data.stats || {};
  const positions = data.current_positions || [];
  const coinBreakdown = data.coin_breakdown || [];
  const avHistory = data.av_history || [];
  const levStats = data.leverage_stats || {};

  // Compute aggregates like HyperTracker
  const cryptoPositions = positions.filter(p => !p.asset_class || p.asset_class === "crypto");
  const tradfiPositions = positions.filter(p => p.asset_class && p.asset_class !== "crypto");
  const longValue = positions.filter(p => p.side === "LONG").reduce((s, p) => s + (p.size_usd || 0), 0);
  const shortValue = positions.filter(p => p.side === "SHORT").reduce((s, p) => s + (p.size_usd || 0), 0);
  const totalValue = longValue + shortValue;
  const sumPnl = positions.reduce((s, p) => s + (p.unrealized_pnl || 0), 0);

  const perpsLabel = tradfiPositions.length > 0
    ? `Positions (${cryptoPositions.length} crypto + ${tradfiPositions.length} tradfi)`
    : `Perps (${positions.length})`;

  const sections = [
    { key: "positions", label: perpsLabel },
    { key: "trades", label: `Trades (${trades.length})` },
    { key: "coins", label: "Coin Stats" },
  ];

  return (
    <GlassCard style={{ padding: 0, overflow: "hidden" }}>
      {/* ── HEADER ROW ── */}
      <div style={{
        padding: "16px 16px 12px",
        borderBottom: `1px solid ${T.overlay08}`,
        background: T.overlay02,
        display: "flex", alignItems: "flex-start", justifyContent: "space-between",
      }}>
        <div style={{ flex: 1, minWidth: 0, display: "flex", alignItems: "flex-start", gap: 14 }}>
          <WalletAvatar address={address} size={44} />
          <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <span className="wtag wtag-head" title={address}><span className="wtag-name">{codename(address)}</span></span>
            <RiskBadge score={data.risk_score} />
          </div>
          {/* Full address + copy */}
          <div style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 4 }}>
            <span title={address} style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text3, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {shortAddr(address)}
            </span>
            <button
              type="button"
              aria-label="Copy the full address"
              title={address}
              onClick={(e) => {
                e.stopPropagation();
                navigator.clipboard?.writeText(address).then(() => {
                  setCopied(true);
                  setTimeout(() => setCopied(false), 1200);
                }).catch(() => {});
              }}
              style={{
                fontFamily: T.mono, fontSize: T.textXs, fontWeight: 600,
                color: copied ? T.green : T.accent, background: "none", border: 0,
                padding: 0, cursor: "pointer", flexShrink: 0,
              }}
            >
              {copied ? "Copied" : "Copy"}
            </button>
          </div>
          {/* Tags */}
          <div style={{ marginTop: 6 }}>
            <WalletTags data={data} />
            {data.entity?.note && (
              <div style={{ fontFamily: T.font, fontSize: T.textXs, color: T.text3, marginTop: 4 }}
                title="These wallets hold the same coins and trade them together, so trader counts take them once">
                {data.entity.note}
              </div>
            )}
          </div>
          </div>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
          {followFailed && (
            <span role="status" style={{ fontFamily: T.font, fontSize: T.textXs, color: T.yellow }}>Not saved</span>
          )}
          <Link to={profilePath(address)} className="te-link" style={{ fontSize: T.textSm, fontWeight: 600, marginRight: 6 }}
            title="The trader's page: positions with their fills on the chart, and closed trades">Full profile</Link>
          <button
            type="button"
            onClick={toggleFollow}
            disabled={followBusy}
            title={isFollowing ? "Unfollow this wallet" : "Follow: list this wallet's position changes under Following"}
            aria-pressed={isFollowing}
            style={{
              height: 30, padding: "0 4px", background: "none", border: 0,
              fontFamily: T.font, fontSize: T.textSm, fontWeight: 600,
              color: isFollowing ? T.accent : T.text3, cursor: followBusy ? "wait" : "pointer",
            }}
          >
            {isFollowing ? "Following" : "Follow"}
          </button>
          <button
            type="button"
            aria-label="Close"
            onClick={onClose}
            style={{
              width: 30, height: 30, borderRadius: 8,
              border: `1px solid ${T.overlay10}`, background: T.overlay04, color: T.text3,
              fontSize: 14, cursor: "pointer",
              display: "flex", alignItems: "center", justifyContent: "center",
              transition: "all 0.15s",
            }}
            onMouseEnter={e => { e.currentTarget.style.background = T.overlay10; e.currentTarget.style.color = T.text1; }}
            onMouseLeave={e => { e.currentTarget.style.background = T.overlay04; e.currentTarget.style.color = T.text3; }}
          >
            {"\u2715"}
          </button>
        </div>
      </div>

      {/* ── EQUITY CURVE (full width, tighter) ── */}
      <div style={{
        padding: "8px 12px 4px",
        borderBottom: `1px solid ${T.overlay08}`,
      }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
          <div style={{ display: "flex", alignItems: "baseline", gap: 10 }}>
            <span style={{ fontFamily: T.mono, fontSize: 20, fontWeight: 700, color: T.text1 }}>
              {fmt$(data.account_value || 0)}
            </span>
            <span style={{
              fontFamily: T.mono, fontSize: 13, fontWeight: 700,
              color: sumPnl >= 0 ? T.green : T.red,
            }}>
              {fmtSignedUsd(sumPnl)}
              {data.account_value > 0 && (
                <span style={{ opacity: 0.7, marginLeft: 4 }}>
                  ({fmtSignedPct((sumPnl / data.account_value) * 100, 2)})
                </span>
              )}
            </span>
          </div>
          {avHistory.length >= 2 && (() => {
            const first = avHistory[0]?.value ?? avHistory[0];
            const last = avHistory[avHistory.length - 1]?.value ?? avHistory[avHistory.length - 1];
            const pnl = last - first;
            const pctChg = first > 0 ? ((pnl / first) * 100) : 0;
            const color = pnl >= 0 ? T.green : T.red;
            const since = avHistory[0]?.timestamp ? shortDate(avHistory[0].timestamp) : null;
            return (
              <div style={{ textAlign: "right" }}>
                <span style={{ fontFamily: T.mono, fontSize: 13, fontWeight: 700, color, whiteSpace: "nowrap" }}>
                  {fmtSignedPct(pctChg, 2)}
                </span>
                <span style={{ fontFamily: T.mono, fontSize: T.textXs, color, marginLeft: 4, whiteSpace: "nowrap" }}>
                  ({fmtSignedUsd(pnl)})
                </span>
                {/* Phones: "since" on its own line under the change, never split mid-phrase. */}
                {since && (
                  <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text4, marginLeft: isMobile ? 0 : 4, whiteSpace: "nowrap", display: isMobile ? "block" : undefined }}>
                    since {since}
                  </span>
                )}
              </div>
            );
          })()}
        </div>
        <EquityChart data={avHistory} height={100} />
      </div>

      {/* ── STATS ROW (compact horizontal strip) ── */}
      <div style={{
        padding: "8px 12px",
        display: "flex", gap: 12, flexWrap: "wrap", alignItems: "stretch",
        borderBottom: `1px solid ${T.overlay08}`,
      }}>
        {/* Bias gauge */}
        <BiasGauge positions={positions} />

        {/* Leverage */}
        <div style={{
          padding: "8px 12px", borderTop: `1px solid ${T.overlay10}`,
          display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center",
        }}>
          <LeverageGauge value={levStats.avg_leverage} size={60} />
          <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text4, letterSpacing: "0.06em" }}>
            Leverage
          </span>
        </div>

        {/* Stats grid. ROI and PnL are the leaderboard's 30-day figures; ROI is
            empty when the wallet started the month with almost no equity. */}
        <div style={{
          flex: 1, minWidth: 180,
          padding: "6px 12px", borderTop: `1px solid ${T.overlay10}`,
          display: "grid", gridTemplateColumns: "1fr 1fr",
          gap: "2px 16px", alignContent: "center",
        }}>
          {[
            ["30d ROI", fmtSignedPct(data.monthly_roi), data.monthly_roi == null ? T.text4 : data.monthly_roi >= 0 ? T.green : T.red],
            ["30d PnL", fmtSignedUsd(data.monthly_pnl || 0), (data.monthly_pnl || 0) >= 0 ? T.green : T.red],
            ...(s.total_trades > 0 ? [
              ["Win", `${s.win_rate}% (${s.wins}/${s.total_trades})`, s.win_rate > 50 ? T.green : T.red],
              ["Avg", fmtSignedPct(s.avg_pnl_pct, 2), s.avg_pnl_pct > 0 ? T.green : s.avg_pnl_pct < 0 ? T.red : T.text4],
            ] : []),
          ].map(([label, val, color]) => (
            <div key={label} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text4 }}>{label}</span>
              <span style={{ fontFamily: T.mono, fontSize: T.textXs, fontWeight: 700, color }}>{val}</span>
            </div>
          ))}
        </div>

        {/* Best/Worst trades: a win is never shown as the worst trade */}
        {(() => {
          const best = s.best_trade?.pnl > 0 ? s.best_trade : null;
          const worst = s.worst_trade?.pnl < 0 ? s.worst_trade : null;
          if (!best && !worst) return null;
          return (
            <div style={{
              display: "flex", flexDirection: "column", gap: 3, justifyContent: "center",
            }}>
              {best && (
                <span style={{ fontFamily: T.mono, fontSize: T.textXs, fontWeight: 600, color: T.green, whiteSpace: "nowrap" }}>
                  Best: {best.coin} {best.side} {fmtSignedUsd(best.pnl)} ({fmtSignedPct(best.pnl_pct, 1)})
                </span>
              )}
              {worst && (
                <span style={{ fontFamily: T.mono, fontSize: T.textXs, fontWeight: 600, color: T.red, whiteSpace: "nowrap" }}>
                  Worst: {worst.coin} {worst.side} {fmtSignedUsd(worst.pnl)} ({fmtSignedPct(worst.pnl_pct, 1)})
                </span>
              )}
            </div>
          );
        })()}
      </div>

      {/* ── SECTION TABS (Perps / Trades / Coin Stats) ── */}
      <div style={{ padding: "0 12px", borderBottom: `1px solid ${T.overlay08}` }}>
        <Tabs small label="Wallet sections" items={sections} value={activeSection} onChange={setActiveSection} />
      </div>

      {/* ── POSITION SUMMARY STRIP (like HyperTracker) ── */}
      {activeSection === "positions" && positions.length > 0 && (
        <div className="hl-valsum" style={{
          padding: "10px 16px",
          display: "flex", gap: 16, flexWrap: "wrap", alignItems: "center",
          borderBottom: `1px solid ${T.overlay08}`,
          background: T.overlay02,
        }}>
          <span style={{ fontFamily: T.mono, fontSize: 12 }}>
            <span style={{ color: T.text4 }}>Long Value: </span>
            <span style={{ color: T.green, fontWeight: 600 }}>{fmt$(longValue)}</span>
          </span>
          <span className="hl-valsep" style={{ color: T.text4 }}>|</span>
          <span style={{ fontFamily: T.mono, fontSize: 12 }}>
            <span style={{ color: T.text4 }}>Short Value: </span>
            <span style={{ color: T.red, fontWeight: 600 }}>{fmt$(shortValue)}</span>
          </span>
          <span className="hl-valsep" style={{ color: T.text4 }}>|</span>
          <span style={{ fontFamily: T.mono, fontSize: 12 }}>
            <span style={{ color: T.text4 }}>Total: </span>
            <span style={{ color: T.text1, fontWeight: 600 }}>{fmt$(totalValue)}</span>
          </span>
          <span className="hl-valsum-pnl" style={{ marginLeft: "auto", fontFamily: T.mono, fontSize: 12 }}>
            <span style={{ color: T.text4 }}>Sum PNL: </span>
            <span style={{ color: sumPnl >= 0 ? T.green : T.red, fontWeight: 700 }}>
              {fmtSignedUsd(sumPnl)}
            </span>
          </span>
        </div>
      )}

      {/* ── SECTION CONTENT ── */}
      <div style={{ overflowX: "auto" }}>
        {/* POSITIONS (HyperTracker layout: Token, Amount, Value, Avg Entry, PNL/ROE, Lev, Dist. to Liq, Age) */}
        {activeSection === "positions" && (
          <>
            {positions.length === 0 ? (
              <div style={{ padding: 16, textAlign: "center", fontFamily: T.mono, fontSize: 13, color: T.text4 }}>
                No open positions
              </div>
            ) : isMobile ? (
              <div>
                {positions.map((p, i) => {
                  const roe = p.return_on_equity;
                  const pnl = p.unrealized_pnl || 0;
                  return (
                    <PhoneRow key={i} stripe={i % 2 === 1}>
                      <div style={phoneLine}>
                        <TokenLogo symbol={logoKey(p.coin)} size={20} />
                        <span style={{ fontFamily: T.mono, fontSize: 13, fontWeight: 700, color: T.text1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{p.coin}</span>
                        <SideTag side={p.side} pad="1px 5px" />
                        <span style={{ marginLeft: "auto", display: "flex", flexDirection: "column", alignItems: "flex-end", fontFamily: T.mono }}>
                          <span style={{ fontSize: 13, fontWeight: 600, color: T.text1 }}>{fmt$(p.size_usd)}</span>
                          {p.size != null && (
                            <span style={{ fontSize: T.textXs, color: p.side === "LONG" ? T.green : T.red }}>
                              {p.side === "LONG" ? "+" : "-"}{Math.abs(Number(p.size)).toLocaleString(undefined, { maximumFractionDigits: 4 })}
                            </span>
                          )}
                        </span>
                        <span style={{ alignSelf: "flex-start", fontFamily: T.mono, fontSize: 13, fontWeight: 700, color: pnl >= 0 ? T.green : T.red, minWidth: 56, textAlign: "right" }}>{fmtSignedUsd(pnl)}</span>
                      </div>
                      <div style={{ ...phoneLine, paddingLeft: 28, fontFamily: T.mono, fontSize: T.textXs, color: T.text4 }}>
                        <span style={{ whiteSpace: "nowrap" }}>
                          <span style={{ color: levColor(p.leverage) }}>{p.leverage}x</span> {p.leverage_type || "Cross"} · @ ${(p.entry_px || 0).toLocaleString(undefined, { maximumFractionDigits: 2 })}
                        </span>
                        {roe != null && <span style={{ color: roe >= 0 ? T.green : T.red }}>{fmtSignedPct(roe * 100, 1)}</span>}
                        <div style={{ marginLeft: "auto", width: 96, flexShrink: 0, display: "flex", justifyContent: "flex-end" }} title="Distance to liquidation">
                          <LiqDistBar pct={p.liq_distance_pct} />
                        </div>
                      </div>
                    </PhoneRow>
                  );
                })}
              </div>
            ) : (
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr>
                    {["TOKEN", "SIDE", "VALUE", "AVG ENTRY", "PNL/ROE", "LEV", "DIST. TO LIQ"].map(h => (
                      <th key={h} style={{
                        padding: "8px 8px",
                        fontFamily: T.mono, fontSize: T.textXs, fontWeight: 600,
                        color: T.text4, letterSpacing: "0.05em",
                        borderBottom: `1px solid ${T.border}`,
                        textAlign: h === "TOKEN" || h === "SIDE" ? "left" : h === "DIST. TO LIQ" ? "left" : "right",
                        whiteSpace: "nowrap",
                      }}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {positions.map((p, i) => {
                    const roe = p.return_on_equity;
                    const pnl = p.unrealized_pnl || 0;
                    const stripeBg = i % 2 === 1 ? T.overlay02 : "transparent";
                    return (
                      <tr key={i} style={{ borderBottom: `1px solid ${T.overlay06}`, background: stripeBg }}>
                        {/* TOKEN — coin name + leverage type + asset class badge */}
                        <td style={{ padding: "8px 8px" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
                            <TokenLogo symbol={logoKey(p.coin)} size={20} />
                            <span style={{ fontFamily: T.mono, fontSize: 13, fontWeight: 700, color: T.text1, marginLeft: 3 }}>
                              {p.coin}
                            </span>
                            {p.asset_class && p.asset_class !== "crypto" && (
                              <span style={{
                                fontFamily: T.mono, fontSize: T.textXs, fontWeight: 600,
                                color: T.text3, textTransform: "uppercase", letterSpacing: 0.5,
                              }}>
                                {p.asset_class}
                              </span>
                            )}
                          </div>
                          <div style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text4, paddingLeft: 28 }}>
                            {p.leverage}x {p.leverage_type || "Cross"}{p.dex ? ` · ${p.dex}` : ""}
                          </div>
                        </td>
                        {/* SIDE */}
                        <td style={{ padding: "8px 8px" }}>
                          <SideTag side={p.side} />
                        </td>
                        {/* VALUE */}
                        <td style={{ padding: "8px 8px", textAlign: "right" }}>
                          <div style={{ fontFamily: T.mono, fontSize: 13, fontWeight: 600, color: T.text1 }}>
                            {fmt$(p.size_usd)}
                          </div>
                          {p.size != null && (
                            <div style={{ fontFamily: T.mono, fontSize: T.textXs, color: p.side === "LONG" ? T.green : T.red }}>
                              {p.side === "LONG" ? "+" : "-"}{Number(p.size).toLocaleString(undefined, { maximumFractionDigits: 4 })}
                            </div>
                          )}
                        </td>
                        {/* AVG ENTRY */}
                        <td style={{ padding: "8px 8px", textAlign: "right", fontFamily: T.mono, fontSize: 12, color: T.text3 }}>
                          ${(p.entry_px || 0).toLocaleString(undefined, { maximumFractionDigits: 2 })}
                        </td>
                        {/* PNL/ROE */}
                        <td style={{ padding: "8px 8px", textAlign: "right" }}>
                          <div style={{
                            fontFamily: T.mono, fontSize: 13, fontWeight: 700,
                            color: pnl >= 0 ? T.green : T.red,
                          }}>
                            {fmtSignedUsd(pnl)}
                          </div>
                          {roe != null && (
                            <div style={{
                              fontFamily: T.mono, fontSize: T.textXs,
                              color: roe >= 0 ? T.green : T.red,
                            }}>
                              {fmtSignedPct(roe * 100, 2)}
                            </div>
                          )}
                        </td>
                        {/* LEV */}
                        <td style={{ padding: "8px 8px", textAlign: "right", fontFamily: T.mono, fontSize: 12, color: levColor(p.leverage) }}>
                          {p.leverage}x
                        </td>
                        {/* DIST. TO LIQ (progress bar) */}
                        <td style={{ padding: "8px 8px" }}>
                          <LiqDistBar pct={p.liq_distance_pct} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </>
        )}

        {/* TRADES */}
        {activeSection === "trades" && (
          <>
            {trades.length === 0 ? (
              <div style={{ padding: 24, textAlign: "center", fontFamily: T.mono, fontSize: 13, color: T.text4 }}>
                No trades detected yet — trades appear as positions open and close over time.
              </div>
            ) : isMobile ? (
              <div>
                {trades.map((t, i) => {
                  const statusColor =
                    t.status === "OPENED" ? T.accent :
                    t.status === "CLOSED" ? T.text3 :
                    t.status === "FLIPPED" ? T.yellow : T.text4;
                  return (
                    <PhoneRow key={i}>
                      <div style={phoneLine}>
                        <TokenLogo symbol={logoKey(t.coin)} size={20} />
                        <span style={{ fontFamily: T.mono, fontSize: 13, fontWeight: 600, color: T.text1, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{t.coin}</span>
                        <SideTag side={t.side} pad="1px 5px" />
                        <span style={{ marginLeft: "auto", fontFamily: T.mono, fontSize: 13, color: T.text1 }}>{fmt$(t.size_usd)}</span>
                        <span style={{ fontFamily: T.mono, fontSize: 13, fontWeight: 600, minWidth: 56, textAlign: "right", color: t.status !== "OPENED" ? ((t.pnl || 0) >= 0 ? T.green : T.red) : T.text4 }}>
                          {t.status !== "OPENED" ? fmtSignedUsd(t.pnl || 0) : "--"}
                        </span>
                      </div>
                      <div style={{ ...phoneLine, paddingLeft: 28, fontFamily: T.mono, fontSize: T.textXs, color: T.text4 }}>
                        <span>@ ${(t.entry_px || 0).toLocaleString(undefined, { maximumFractionDigits: 2 })}</span>
                        <span style={{ color: levColor(t.leverage) }}>{t.leverage ? `${t.leverage}x` : "--"}</span>
                        {t.status !== "OPENED" && <span>{fmtSignedPct(t.pnl_pct || 0, 1)}</span>}
                        <span style={{ marginLeft: "auto", fontWeight: 700, color: statusColor }}>{t.status}</span>
                      </div>
                    </PhoneRow>
                  );
                })}
              </div>
            ) : (
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr>
                    {["COIN", "SIDE", "SIZE", "ENTRY", "LEV", "PNL", "STATUS"].map(h => (
                      <th key={h} style={{
                        padding: "8px 8px",
                        fontFamily: T.mono, fontSize: T.textXs, fontWeight: 600,
                        color: T.text4, letterSpacing: "0.06em",
                        borderBottom: `1px solid ${T.border}`,
                        textAlign: h === "COIN" || h === "SIDE" || h === "STATUS" ? "left" : "right",
                      }}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {trades.map((t, i) => {
                    const statusColor =
                      t.status === "OPENED" ? T.accent :
                      t.status === "CLOSED" ? T.text3 :
                      t.status === "FLIPPED" ? T.yellow : T.text4;
                    return (
                      <tr key={i}>
                        <td style={{ padding: "7px 8px", fontFamily: T.mono, fontSize: 13, fontWeight: 600, color: T.text1 }}>
                          <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                            <TokenLogo symbol={logoKey(t.coin)} size={20} />
                            {t.coin}
                          </span>
                        </td>
                        <td style={{ padding: "7px 8px" }}>
                          <SideTag side={t.side} pad="2px 6px" />
                        </td>
                        <td style={{ padding: "7px 8px", textAlign: "right", fontFamily: T.mono, fontSize: 13, color: T.text1 }}>
                          {fmt$(t.size_usd)}
                        </td>
                        <td style={{ padding: "7px 8px", textAlign: "right", fontFamily: T.mono, fontSize: 12, color: T.text3 }}>
                          ${(t.entry_px || 0).toLocaleString(undefined, { maximumFractionDigits: 2 })}
                        </td>
                        <td style={{ padding: "7px 8px", textAlign: "right", fontFamily: T.mono, fontSize: 12, color: levColor(t.leverage) }}>
                          {t.leverage ? `${t.leverage}x` : "--"}
                        </td>
                        <td style={{
                          padding: "7px 8px", textAlign: "right",
                          fontFamily: T.mono, fontSize: 13, fontWeight: 600,
                          color: (t.pnl || 0) >= 0 ? T.green : T.red,
                        }}>
                          {t.status !== "OPENED" ? (
                            <>{fmtSignedUsd(t.pnl || 0)} <span style={{ fontSize: T.textXs, color: T.text4 }}>({fmtSignedPct(t.pnl_pct || 0, 1)})</span></>
                          ) : (
                            <span style={{ color: T.text4 }}>--</span>
                          )}
                        </td>
                        <td style={{ padding: "7px 8px" }}>
                          <span style={{
                            fontFamily: T.mono, fontSize: T.textXs, fontWeight: 700,
                            color: statusColor,
                          }}>
                            {t.status}
                          </span>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </>
        )}

        {/* COIN BREAKDOWN */}
        {activeSection === "coins" && (
          <>
            {coinBreakdown.length === 0 ? (
              <div style={{ padding: 24, textAlign: "center", fontFamily: T.mono, fontSize: 13, color: T.text4 }}>
                No coin stats yet — builds as trades are detected
              </div>
            ) : (
              <table style={{ width: "100%", borderCollapse: "collapse" }}>
                <thead>
                  <tr>
                    {["COIN", "TRADES", "WINS", "WIN RATE", "PNL"].map(h => (
                      <th key={h} style={{
                        padding: "8px 10px",
                        fontFamily: T.mono, fontSize: 12, fontWeight: 600,
                        color: T.text4, letterSpacing: "0.06em",
                        borderBottom: `1px solid ${T.border}`,
                        textAlign: h === "COIN" ? "left" : "right",
                      }}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {coinBreakdown.map((c, i) => (
                    <tr key={i}>
                      <td style={{ padding: "7px 10px", fontFamily: T.mono, fontSize: 13, fontWeight: 600, color: T.text1 }}>{c.coin}</td>
                      <td style={{ padding: "7px 10px", textAlign: "right", fontFamily: T.mono, fontSize: 13, color: T.text2 }}>{c.trades}</td>
                      <td style={{ padding: "7px 10px", textAlign: "right", fontFamily: T.mono, fontSize: 13, color: T.green }}>{c.wins}</td>
                      <td style={{ padding: "7px 10px", textAlign: "right" }}>
                        <span style={{
                          fontFamily: T.mono, fontSize: 12, fontWeight: 600,
                          padding: "2px 6px", borderRadius: 3,
                          color: c.win_rate > 50 ? T.green : T.red,
                          background: `${c.win_rate > 50 ? T.green : T.red}15`,
                        }}>
                          {c.win_rate}%
                        </span>
                      </td>
                      <td style={{
                        padding: "7px 10px", textAlign: "right",
                        fontFamily: T.mono, fontSize: 13, fontWeight: 600,
                        color: c.pnl >= 0 ? T.green : T.red,
                      }}>
                        {fmtSignedUsd(c.pnl)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </>
        )}
      </div>
    </GlassCard>
  );
}

// ─── SYMBOL DETAIL MODAL (enhanced) ─────────────────────────────────────────

const PHONE_SIDE_N = 10;
const fmtPx = (v) => `$${Number(v || 0).toLocaleString(undefined, { maximumFractionDigits: v >= 100 ? 0 : 4 })}`;

function SymbolDetail({ symbol, consensus, onClose, onWalletClick, isMobile }) {
  const [data, setData] = useState(null);
  const [liqClusters, setLiqClusters] = useState([]);
  const [loading, setLoading] = useState(true);
  // Phone: each side opens on its largest wallets so both sides and the clusters stay in reach.
  const [showAllSide, setShowAllSide] = useState({ LONG: false, SHORT: false });

  useEffect(() => {
    setLoading(true);
    setShowAllSide({ LONG: false, SHORT: false });
    // Liquidation clusters come from the positions already held in memory; the
    // rest of the old Pressure payload (orders, book walls) is not polled.
    fetch(`${API}/api/hyperlens/pressure?symbol=${encodeURIComponent(symbol)}`)
      .then(r => r.json())
      .then(d => setLiqClusters(d.liquidation_clusters || []))
      .catch(() => setLiqClusters([]));
    fetch(`${API}/api/hyperlens/positions/${symbol}`)
      .then(r => r.json())
      .then(d => { setData(d); setLoading(false); })
      .catch(() => setLoading(false));
  }, [symbol]);

  const cData = useMemo(() => {
    return (consensus || []).find(c => c.symbol === symbol) || {};
  }, [consensus, symbol]);

  if (loading) {
    return (
      <GlassCard style={{ padding: 40 }}>
        <div style={{ fontFamily: T.mono, fontSize: 13, color: T.text4, textAlign: "center" }}>Loading...</div>
      </GlassCard>
    );
  }

  const positions = data?.positions || [];
  const longs = positions.filter(p => p.side === "LONG").sort((a, b) => (b.size_usd || 0) - (a.size_usd || 0));
  const shorts = positions.filter(p => p.side === "SHORT").sort((a, b) => (b.size_usd || 0) - (a.size_usd || 0));
  const names = viewNames(positions.map(p => p.address));
  const totalLong = longs.reduce((s, p) => s + (p.size_usd || 0), 0);
  const totalShort = shorts.reduce((s, p) => s + (p.size_usd || 0), 0);
  const totalNotional = totalLong + totalShort;
  const longPct = totalNotional > 0 ? (totalLong / totalNotional * 100) : null;
  const totalLongPnl = longs.reduce((s, p) => s + (p.unrealized_pnl || 0), 0);
  const totalShortPnl = shorts.reduce((s, p) => s + (p.unrealized_pnl || 0), 0);
  const avgLongLev = longs.length > 0 ? longs.reduce((s, p) => s + (p.leverage || 0), 0) / longs.length : 0;
  const avgShortLev = shorts.length > 0 ? shorts.reduce((s, p) => s + (p.leverage || 0), 0) / shorts.length : 0;
  const trend = cData.symbol ? cohortFields(cData, "all").trend : null;

  // Wallet row renderer — shared between long/short columns
  const WalletRow = ({ p }) => (
    <div
      onClick={() => onWalletClick?.(p.address)}
      {...(onWalletClick ? keyActivate(() => onWalletClick(p.address)) : {})}
      style={{
        padding: "8px 10px",
        borderBottom: `1px solid ${T.overlay06}`,
        cursor: onWalletClick ? "pointer" : "default",
        transition: "background 0.12s",
        display: "flex", flexDirection: "column", gap: 3,
      }}
      onMouseEnter={e => e.currentTarget.style.background = T.overlay06}
      onMouseLeave={e => e.currentTarget.style.background = "transparent"}
    >
      {/* Row 1: address + size */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
        <span style={{
          fontFamily: T.mono, fontSize: T.textXs, color: T.text1,
          cursor: "pointer", display: "flex", alignItems: "center", gap: 8, minWidth: 0,
        }}>
          <WalletTag address={p.address} name={nameIn(names, p.address)} />
          {p.wallet_roi != null && (
            <span title="The wallet's 30-day return on the Hyperliquid leaderboard" style={{ color: p.wallet_roi >= 0 ? T.green : T.red }}>
              30d {fmtSignedPct(p.wallet_roi)}
            </span>
          )}
        </span>
        <span style={{ fontFamily: T.mono, fontSize: 13, fontWeight: 700, color: T.text1 }}>
          {fmt$(p.size_usd)}
        </span>
      </div>
      {/* Row 2: entry + pnl + leverage + distance to liquidation */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text4 }}>
          @ ${(p.entry_px || 0).toLocaleString(undefined, { maximumFractionDigits: 2 })}
        </span>
        <div style={{ display: "flex", gap: 8, alignItems: "center", fontFamily: T.mono, fontSize: T.textXs }}>
          <span style={{ fontWeight: 600, color: (p.unrealized_pnl || 0) >= 0 ? T.green : T.red }}>
            {p.pnl_pct != null ? fmtSignedPct(p.pnl_pct, 1) : fmtSignedUsd(p.unrealized_pnl || 0)}
          </span>
          {p.pnl_pct != null && p.unrealized_pnl != null && (
            <span style={{ color: T.text4 }}>
              {fmtSignedUsd(p.unrealized_pnl)}
            </span>
          )}
          <span style={{ color: levColor(p.leverage) }}>
            {p.leverage}x
          </span>
          {/* No liquidation price (e.g. well-collateralised cross margin) shows nothing, not 0% */}
          {p.liq_distance_pct > 0 && (
            <span title="Distance from the current price to the liquidation price" style={{ color: pctColor(p.liq_distance_pct) }}>
              LIQ {p.liq_distance_pct.toFixed(0)}%
            </span>
          )}
        </div>
      </div>
    </div>
  );

  // Side column — longs or shorts
  const SideColumn = ({ side, wallets, total, totalPnl, avgLev, color }) => (
    <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column" }}>
      {/* Column header */}
      <div style={{
        padding: "12px 12px 10px",
        borderBottom: `2px solid ${color}30`,
      }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
          <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
            <span style={{
              fontFamily: T.mono, fontSize: T.textXs, fontWeight: 800, letterSpacing: "0.1em",
              color, textTransform: "uppercase",
            }}>
              {side}
            </span>
            <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text4 }}>
              {wallets.length} wallet{wallets.length !== 1 ? "s" : ""}
            </span>
          </div>
          <span style={{ fontFamily: T.mono, fontSize: 15, fontWeight: 700, color }}>
            {fmt$(total)}
          </span>
        </div>
        {/* PnL + avg leverage */}
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span style={{
            fontFamily: T.mono, fontSize: T.textXs, color: T.text4, display: "flex", alignItems: "center", gap: 4,
          }}>
            PNL
            <span style={{ fontWeight: 600, color: totalPnl >= 0 ? T.green : T.red }}>
              {fmtSignedUsd(totalPnl)}
            </span>
          </span>
          <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.text4, display: "flex", alignItems: "center", gap: 4 }}>
            AVG LEV
            <span style={{ fontWeight: 600, color: levColor(avgLev) }}>{avgLev.toFixed(1)}x</span>
          </span>
        </div>
      </div>
      {/* Wallet list: its own scroll beside the other side on desktop; one page scroll on a
          phone, where each side opens on its top wallets by value */}
      <div style={isMobile ? undefined : { overflowY: "auto", maxHeight: 420 }}>
        {(isMobile && !showAllSide[side] ? wallets.slice(0, PHONE_SIDE_N) : wallets).map((p, i) => <WalletRow key={i} p={p} />)}
        {wallets.length === 0 && (
          <div style={{ padding: 20, textAlign: "center", fontFamily: T.mono, fontSize: T.textXs, color: T.text4 }}>
            No {side.toLowerCase()} positions
          </div>
        )}
      </div>
      {isMobile && wallets.length > PHONE_SIDE_N && (
        <div className="pos-more" style={{ padding: "10px 12px" }}>
          {!showAllSide[side] && <span className="pos-dim">Top {PHONE_SIDE_N} by value</span>}
          <button type="button" className="te-link" aria-expanded={showAllSide[side]}
            onClick={() => setShowAllSide(v => ({ ...v, [side]: !v[side] }))}>
            {showAllSide[side] ? `Show top ${PHONE_SIDE_N}` : `Show all ${wallets.length}`}
          </button>
        </div>
      )}
    </div>
  );

  return (
    // overflow: clip (not hidden) on a phone so the header can stick to the top of the sheet
    <GlassCard style={{ padding: 0, overflow: isMobile ? "clip" : "hidden" }}>
      {/* Header: stays at the top of the phone sheet so Close is always in reach */}
      <div style={{
        padding: isMobile ? "14px 12px" : "16px 20px",
        borderBottom: `1px solid ${T.overlay08}`,
        background: isMobile ? T.stickyBg : T.overlay02,
        ...(isMobile ? { position: "sticky", top: 0, zIndex: 3 } : null),
        display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8,
      }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <div style={{ width: 3, height: 20, borderRadius: 2, background: T.accent, flexShrink: 0 }} />
          <TokenLogo symbol={logoKey(symbol)} size={20} />
          <span style={{ fontFamily: T.mono, fontSize: T.textXl, fontWeight: 700, color: T.text1 }}>
            {symbol}
          </span>
          <span className="terminal-status" style={{
            fontFamily: T.mono, fontSize: T.textSm, color: T.text4, fontWeight: 600,
          }}>
            {positions.length} wallet{positions.length !== 1 ? "s" : ""}
          </span>
          {trend && <TrendCell trend={trend} />}
        </div>
        <button
          type="button"
          aria-label="Close"
          onClick={onClose}
          style={{
            width: 30, height: 30, borderRadius: 8,
            border: `1px solid ${T.overlay10}`, background: T.overlay04, color: T.text3,
            fontSize: 14, cursor: "pointer",
            display: "flex", alignItems: "center", justifyContent: "center",
            transition: "all 0.15s", flexShrink: 0,
          }}
          onMouseEnter={e => { e.currentTarget.style.background = T.overlay10; e.currentTarget.style.color = T.text1; }}
          onMouseLeave={e => { e.currentTarget.style.background = T.overlay04; e.currentTarget.style.color = T.text3; }}
        >
          {"✕"}
        </button>
      </div>

      {/* Tug-of-war bar — long vs short notional; nothing to draw without positions */}
      {longPct != null && (
        <div style={{ padding: "10px 16px 8px", borderBottom: `1px solid ${T.overlay08}` }}>
          <div style={{
            height: 6, borderRadius: 3, overflow: "hidden",
            background: T.overlay06, display: "flex",
          }}>
            <div style={{
              width: `${longPct}%`, height: "100%",
              background: `linear-gradient(90deg, ${T.green}90, ${T.green}60)`,
              borderRadius: "3px 0 0 3px",
              transition: "width 0.4s ease",
            }} />
            <div style={{
              width: `${100 - longPct}%`, height: "100%",
              background: `linear-gradient(90deg, ${T.red}60, ${T.red}90)`,
              borderRadius: "0 3px 3px 0",
              transition: "width 0.4s ease",
            }} />
          </div>
          <div style={{
            display: "flex", justifyContent: "space-between", marginTop: 4,
          }}>
            <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.green, fontWeight: 600 }}>
              {longPct.toFixed(0)}% LONG
            </span>
            <span style={{ fontFamily: T.mono, fontSize: T.textXs, color: T.red, fontWeight: 600 }}>
              {(100 - longPct).toFixed(0)}% SHORT
            </span>
          </div>
        </div>
      )}

      {/* Longs | Shorts: side by side on desktop, stacked on a phone */}
      {positions.length > 0 && (
        <div style={{
          display: "flex", flexDirection: isMobile ? "column" : "row",
          borderTop: `1px solid ${T.overlay06}`,
        }}>
          <SideColumn
            side="LONG" wallets={longs} total={totalLong}
            totalPnl={totalLongPnl} avgLev={avgLongLev} color={T.green}
          />
          {!isMobile && <div style={{ width: 1, background: T.overlay10, flexShrink: 0 }} />}
          <SideColumn
            side="SHORT" wallets={shorts} total={totalShort}
            totalPnl={totalShortPnl} avgLev={avgShortLev} color={T.red}
          />
        </div>
      )}

      {/* Liquidation prices within 1% of each other, held by two or more wallets */}
      {liqClusters.length > 0 && (
        <div style={{ padding: "12px 16px", borderTop: `1px solid ${T.overlay08}` }}>
          <div style={{ fontFamily: T.font, fontSize: T.textXs, fontWeight: 700, color: T.text3, letterSpacing: "0.08em", textTransform: "uppercase", marginBottom: 6 }}
            title="Liquidation prices within 1% of each other, shared by two or more tracked wallets">
            Liquidation clusters
          </div>
          {liqClusters.slice(0, 5).map((cl, i) => (
            <div key={i} style={{ display: "flex", justifyContent: "space-between", gap: 8, flexWrap: "wrap", padding: "4px 0", fontFamily: T.mono, fontSize: T.textXs, color: T.text2 }}>
              <span>{cl.min_price === cl.max_price ? fmtPx(cl.avg_price) : `${fmtPx(cl.min_price)} to ${fmtPx(cl.max_price)}`}</span>
              <span style={{ color: T.text3 }}>
                {cl.wallet_count} wallets · {fmt$(cl.total_size_usd)} ·{" "}
                <span style={{ color: cl.dominant_side === "LONG" ? T.green : T.red }}>mostly {String(cl.dominant_side).toLowerCase()}</span>
              </span>
            </div>
          ))}
        </div>
      )}

      {positions.length === 0 && (
        <div style={{ padding: 24, textAlign: "center", fontFamily: T.mono, fontSize: 13, color: T.text4 }}>
          No positions found for {symbol}
        </div>
      )}
    </GlassCard>
  );
}


// View tabs. Keys are stable; to add a view, add an entry here and a matching
// `tab === key` branch in the panel body. Four views show; the rest sit under "More views".
const MAIN_TABS = [
  { key: "consensus", label: "Consensus" },
  { key: "proven", label: "Proven", title: "How a steady list of large, proven traders is positioned" },
  { key: "favorites", label: "Following", title: "Traders you follow, and their position changes" },
  { key: "leaderboard", label: "Leaderboard", title: "Profitable traders ranked by PnL" },
];
const MORE_TABS = [
  { key: "heatmap", label: "Lean", title: "Size-weighted long/short lean per symbol" },
  { key: "cohorts", label: "Cohorts", title: "How groups of wallets lean, now and over time" },
  { key: "positioning", label: "Positioning", title: "Where tracked traders are positioned, next to the engine's reading" },
];
const VIEW_TABS = [...MAIN_TABS, ...MORE_TABS];
const MORE_KEYS = new Set(MORE_TABS.map(v => v.key));

// Consensus, Proven, Following and Leaderboard, then "More views", which opens a second row with the other three.
// The row stays open while one of them is the view.
function TabSwitcher({ active, onChange }) {
  const inMore = MORE_KEYS.has(active);
  const [moreOpen, setMoreOpen] = useState(inMore);
  const showMore = moreOpen || inMore;
  return (
    <div className="tl-views-wrap" style={{ display: "flex", flexDirection: "column", minWidth: 0 }}>
      <div className="tl-views">
        <Tabs label="Traders view" items={MAIN_TABS} value={inMore ? null : active} onChange={(k) => { setMoreOpen(false); onChange(k); }} />
        <button type="button" className="tl-more" aria-expanded={showMore} aria-pressed={inMore}
          onClick={() => { if (!inMore) setMoreOpen(v => !v); }}>
          <span className="tl-more-long">More views</span><span className="tl-more-short">More</span>
          <svg width="10" height="10" viewBox="0 0 12 12" aria-hidden="true" style={{ transform: showMore ? "rotate(180deg)" : "none", transition: "transform 0.2s ease" }}>
            <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
      </div>
      {showMore && (
        <div className="tl-sub">
          <Tabs small label="More views" items={MORE_TABS} value={active} onChange={onChange} />
        </div>
      )}
    </div>
  );
}

// ─── WALLET GROUP ───────────────────────────────────────────────────────────

// No "Both" option: the consensus API has no per-symbol figures for wallets in
// both groups, and showing all-wallet numbers under that label would mislead.
// `api` is the positioning endpoint's name for the group.
const COHORT_OPTIONS = [
  { key: "money_printers", api: "profitable", label: "Profitable traders" },
  { key: "smart_money", api: "large", label: "Large accounts" },
  { key: "all", label: "All wallets" },
];
const cohortApi = (k) => COHORT_OPTIONS.find(o => o.key === k)?.api || null;

const BASIS_TITLE = "Wallets read in the last 2.5 hours (quiet wallets are read less often), with at least $5K in their perp account and no more than 25 open positions (market makers are left out).";

// ═══════════════════════════════════════════════════════════════════════════════
// MAIN PANEL
// ═══════════════════════════════════════════════════════════════════════════════

const VIEW_KEYS = new Set(VIEW_TABS.map(v => v.key));
const VIEW_STORE = "rcce-traders-view";
// The address names a view by its tab label (?view=lean, ?view=following); the older internal
// names still open the same views.
const VIEW_SLUG = { favorites: "following", heatmap: "lean" };
const SLUG_VIEW = { following: "favorites", lean: "heatmap" };
const viewFromUrl = v => (v ? SLUG_VIEW[v] || (VIEW_KEYS.has(v) ? v : null) : null);
const slugOf = k => VIEW_SLUG[k] || k;
function storedView() {
  try { const v = localStorage.getItem(VIEW_STORE); return VIEW_KEYS.has(v) ? v : null; } catch { return null; }
}

export default function HyperLensPanel({ isMobile }) {
  // The view comes from ?view=, else the last one used here, else Consensus. The Leaderboard has
  // its own address, /traders/leaderboard (?window=7d|all; 30 days by default).
  const [searchParams, setSearchParams] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const onBoard = location.pathname.replace(/\/+$/, "") === "/traders/leaderboard";
  const rawView = searchParams.get("view");
  const urlView = viewFromUrl(rawView);
  const [tabState, setTabState] = useState(() => urlView || storedView() || "consensus");
  const tab = onBoard ? "leaderboard" : tabState;
  const setTab = useCallback((v) => {
    try { localStorage.setItem(VIEW_STORE, v); } catch { /* storage blocked: the address still carries it */ }
    if (v === "leaderboard") { navigate("/traders/leaderboard"); return; }
    setTabState(v);
    if (onBoard) navigate(v === "consensus" ? "/traders" : `/traders?view=${slugOf(v)}`);
  }, [onBoard, navigate]);
  const boardWindow = WINDOW_KEYS.has(searchParams.get("window")) ? searchParams.get("window") : "30d";
  const setBoardWindow = (w) => {
    const next = new URLSearchParams(searchParams);
    if (w === "30d") next.delete("window"); else next.set("window", w);
    setSearchParams(next, { replace: true });
  };
  // A link or back/forward that changes ?view= moves the view; otherwise ?view= follows the
  // view (Consensus, the default, keeps a clean /traders). The last view being the Leaderboard
  // sends /traders there.
  const lastUrlView = useRef(rawView);
  useEffect(() => {
    if (onBoard) return;
    if (tabState === "leaderboard") {
      if (urlView) { setTabState(urlView); return; }
      navigate("/traders/leaderboard", { replace: true });
      return;
    }
    if (rawView !== lastUrlView.current) {
      lastUrlView.current = rawView;
      if (urlView && urlView !== tab) { setTabState(urlView); return; }
    }
    const want = tab === "consensus" ? null : slugOf(tab);
    if ((rawView || null) === want) return;
    const next = new URLSearchParams(searchParams);
    if (want) next.set("view", want); else next.delete("view");
    lastUrlView.current = want;
    setSearchParams(next, { replace: true });
  }, [tab, rawView, onBoard]);  // eslint-disable-line react-hooks/exhaustive-deps
  const [filter, setFilter] = useState("");
  // Profitable traders by default: the per-coin summary. Large accounts use the same summary;
  // all wallets keep the full consensus table.
  const [cohort, setCohort] = useState("money_printers");
  const [status, setStatus] = useState({});
  const [consensus, setConsensus] = useState([]);
  const [groupRows, setGroupRows] = useState({});
  // as_of / stale of the two feeds (a small "as of" shows when the server served its last good copy).
  const [consensusMeta, setConsensusMeta] = useState(null);
  const [groupMeta, setGroupMeta] = useState({});
  const [selectedWallet, setSelectedWallet] = useState(null);
  const [selectedSymbol, setSelectedSymbol] = useState(null);
  const [loading, setLoading] = useState(true);
  const api = cohortApi(cohort);

  const loadData = useCallback(async () => {
    try {
      // Consensus rows carry every cohort's figures, so a cohort switch needs no refetch.
      const [statusRes, consensusRes] = await Promise.all([
        fetch(`${API}/api/hyperlens/status`).then(r => r.json()),
        apiFetch("/api/hyperlens/consensus").then(r => r.json()),
      ]);
      setStatus(statusRes);
      setConsensus(consensusRes.consensus || []);
      setConsensusMeta({ as_of: consensusRes.as_of, stale: consensusRes.stale });
    } catch (err) {
      console.warn("HyperLens fetch failed:", err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
    return pollWhileVisible(loadData, 30_000);
  }, [loadData]);

  // The group's per-coin rows (counts, dollars, median entries, a day ago); cached a minute server side.
  // undefined: loading; null: unavailable.
  useEffect(() => {
    if (!api) return undefined;
    let cancelled = false;
    const load = () => apiFetch(`/api/hyperlens/positioning?cohort=${api}`)
      .then(r => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then(d => {
        if (cancelled) return;
        setGroupRows(g => ({ ...g, [api]: d.rows || [] }));
        setGroupMeta(m => ({ ...m, [api]: { as_of: d.as_of, stale: d.stale } }));
      })
      .catch(() => { if (!cancelled) setGroupRows(g => ({ ...g, [api]: g[api] || null })); });
    load();
    const stop = pollWhileVisible(load, 60_000);
    return () => { cancelled = true; stop(); };
  }, [api]);

  const rows = api ? groupRows[api] : null;
  const summary = useMemo(() => (rows ? summaryRows(rows).shown : []), [rows]);
  const sides = sideCounts(summary);
  const counts = trendCounts(consensus, cohort);
  const tracked = status.tracked_wallets || 0;
  const fresh = status.fresh_wallets;
  // Under 60% of wallets updated recently, the summary rests on a partial set.
  const partial = tracked > 0 && fresh != null && fresh < 0.6 * tracked;
  const groupView = tab === "consensus" || tab === "heatmap";
  const openSymbol = (sym) => { setSelectedSymbol(sym); setSelectedWallet(null); };
  // The summary's counts (traders per side) on its own view; the size-weighted trend elsewhere.
  const bySide = api && tab === "consensus";
  const statusItems = bySide
    ? [[sides.long, "BULLISH", T.green], [sides.short, "BEARISH", T.red], [sides.mixed, "MIXED", T.text3]]
    : [[counts.BULLISH, "BULLISH", T.green], [counts.BEARISH, "BEARISH", T.red], [counts.NEUTRAL, "NEUTRAL", T.text3]];
  const ready = bySide ? !!rows : consensus.length > 0;
  const summaryLoading = api && rows === undefined;
  // The wallet group: a quiet select, on the status line on a phone and beside the filter on desktop.
  const groupSelect = (
    <select className="tl-group" aria-label="Wallet group" value={cohort} onChange={e => setCohort(e.target.value)}>
      {COHORT_OPTIONS.map(o => <option key={o.key} value={o.key}>{o.label}</option>)}
    </select>
  );

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      {/* Header card (the page's hero card: it carries the one machined metal edge) */}
      <GlassCard className="hyperlens-summary" style={{ padding: 0, overflow: "hidden" }}>
        {/* The consensus status line; the Leaderboard carries its own explanation. */}
        {tab !== "leaderboard" && tab !== "proven" && <div style={{ padding: isMobile ? "12px 16px 2px" : "14px 16px 2px", display: "flex", flexDirection: "column", gap: 4 }}>
          <div className="tl-status">
            <div className="tl-counts" style={{ opacity: partial ? 0.55 : 1 }}>
              {ready && statusItems.map(([n, key, color]) => (
                <span key={key} className="terminal-status" style={{
                  fontFamily: T.mono, fontSize: T.textSm, fontWeight: 700,
                  color: n ? color : T.text4, letterSpacing: "0.06em",
                }}>
                  {n} {key}
                </span>
              ))}
              <HelpTip title="Traders" width={380} label="About this page">
                {bySide ? <>
                  <p>{groupDefinitions(status).profitable}</p>
                  <p>{groupDefinitions(status).large}</p>
                  <p>{groupDefinitions(status).netting}</p>
                  <p>One row per coin held by {SUMMARY_MIN} or more of them, most traders first: how many are long and short, their dollars, and the price against the median entry of the side most of them are on (green when that side is in profit). 24h is the change in traders long and short since a day ago. Open a row for the largest wallets on each side.</p>
                  <p>Bullish or bearish: at least 15% more of them long than short, or the reverse; otherwise mixed.</p>
                </> : <>
                  <p>{groupDefinitions(status).profitable}</p>
                  <p>{groupDefinitions(status).large} {groupDefinitions(status).tracked}</p>
                  <p>{api ? (cohort === "money_printers" ? "Profitable traders" : "Large accounts") : "Every tracked wallet"}, per symbol. The trend weighs position size: past 15% either way it reads bullish or bearish. Symbols with fewer than {MIN_WALLETS} wallets positioned get no trend.</p>
                  <p>{BASIS_TITLE}</p>
                </>}
              </HelpTip>
            </div>
            {groupView && isMobile && groupSelect}
          </div>
          {partial && (
            <div title={BASIS_TITLE} style={{ fontFamily: T.font, fontSize: T.textXs, color: T.yellow }}>
              Only {fresh} of {tracked} wallets were read in the last 2.5 hours, so these figures cover a partial set.
            </div>
          )}
        </div>}

        {/* View tabs, and the symbol filter on desktop */}
        <div style={{
          padding: isMobile ? "0 4px" : "0 4px",
          display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 10,
          paddingTop: tab === "leaderboard" || tab === "proven" ? 6 : undefined,
        }}>
          <TabSwitcher active={tab} onChange={setTab} />
          {!isMobile && <div style={{ display: "flex", alignItems: "center", gap: 16, padding: "4px 12px 0 0" }}>
          {tab === "leaderboard" && <div style={{ paddingTop: 6 }}><WindowSwitch value={boardWindow} onChange={setBoardWindow} /></div>}
          {groupView && groupSelect}
          {tab === "consensus" && (
            <input
              type="text"
              placeholder="Filter"
              aria-label="Filter by symbol"
              value={filter}
              onChange={e => setFilter(e.target.value)}
              style={{
                fontFamily: T.mono, fontSize: T.textSm, fontWeight: 500,
                padding: "6px 12px", borderRadius: 8,
                border: `1px solid ${T.overlay10}`,
                background: T.overlay04, color: T.text1,
                outline: "none", width: 140,
                transition: "all 0.2s ease",
                letterSpacing: "0.03em",
              }}
              onFocus={e => { e.target.style.borderColor = T.accent; e.target.style.boxShadow = `0 0 0 2px ${T.accentDim}`; }}
              onBlur={e => { e.target.style.borderColor = T.overlay10; e.target.style.boxShadow = "none"; }}
            />
          )}
          </div>}
        </div>
      </GlassCard>

      {/* Modals */}
      {selectedWallet && (
        <ModalOverlay onClose={() => setSelectedWallet(null)} label={`Wallet ${codename(selectedWallet)}`}>
          <WalletDetail address={selectedWallet} onClose={() => setSelectedWallet(null)} isMobile={isMobile} />
        </ModalOverlay>
      )}
      {selectedSymbol && (
        <ModalOverlay onClose={() => setSelectedSymbol(null)}>
          <SymbolDetail
            symbol={selectedSymbol}
            consensus={consensus}
            onClose={() => setSelectedSymbol(null)}
            onWalletClick={(addr) => { setSelectedWallet(addr); setSelectedSymbol(null); }}
            isMobile={isMobile}
          />
        </ModalOverlay>
      )}

      {tab === "consensus" && <AsOf data={consensusMeta} also={api ? groupMeta[api] : null}
        style={{ display: "block", textAlign: "right", margin: "0 2px 4px" }} />}

      {/* Main content */}
      {/* Cohorts reads the sweep's own tables, so it does not wait for HyperLens data. */}
      {(tab === "consensus" && api ? summaryLoading : loading && tab !== "cohorts" && tab !== "proven" && tab !== "positioning" && tab !== "favorites" && tab !== "leaderboard") ? (
        <GlassCard style={{ padding: 0, overflow: "hidden" }}>
          <TableSkeleton rows={10} cols={isMobile ? 3 : 5} />
        </GlassCard>
      ) : (
        <GlassCard style={{ padding: 0, overflow: "hidden" }}>
          {tab === "favorites" && <FollowingView />}
          {tab === "leaderboard" && <TraderLeaderboard window={boardWindow} onWindow={setBoardWindow} showSwitch={isMobile} />}
          {tab === "consensus" && api && (rows === null
            ? <div className="ts-empty">Positioning unavailable</div>
            : <TraderSummary
              rows={rows}
              filter={isMobile ? "" : filter}
              cohort={api}
              isMobile={isMobile}
              onWalletClick={(addr) => navigate(profilePath(addr))}
              onSymbolClick={openSymbol}
            />)}
          {tab === "consensus" && !api && (
            <ConsensusTable
              consensus={consensus}
              filter={filter}
              onSymbolClick={openSymbol}
              isMobile={isMobile}
              cohort={cohort}
            />
          )}
          {tab === "heatmap" && (
            <HeatmapGrid
              consensus={consensus}
              onSymbolClick={openSymbol}
              cohort={cohort}
              isMobile={isMobile}
            />
          )}
          {tab === "cohorts" && <CohortsView />}
          {tab === "proven" && <ProvenTradersView />}
          {tab === "positioning" && <PositioningView />}
        </GlassCard>
      )}
    </div>
  );
}
