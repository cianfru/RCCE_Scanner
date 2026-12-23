import { notificationDigest, splitTabs } from "../utils/notificationDigest.js";
import Tabs from "./Tabs.jsx";
import HelpTip from "./HelpTip.jsx";
import { useState, useEffect, useRef, useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { T, getBaseSymbol } from "../theme";
import TokenLogo from "./TokenLogo.jsx";
import { useWallet } from "../WalletContext.jsx";
import { useSharedWorker } from "../hooks/useSharedWorker.js";
import { useWebSocket } from "../hooks/useWebSocket.js";
import { pollWhileVisible } from "../utils/visiblePoll.js";

const API_BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

const DISMISSED_KEY = "rcce-bell-dismissed";
const DISMISS_TTL_MS = 24 * 60 * 60 * 1000; // 24 hours: unusual moves stay listed that long
const TAB_KEY = "rcce-bell-tab";
const TABS = [{ key: "unusual", label: "Unusual" }, { key: "setups", label: "Setups" }];
const readTab = () => { try { return localStorage.getItem(TAB_KEY) === "setups" ? "setups" : "unusual"; } catch { return "unusual"; } };

function getDismissed() {
  try {
    const raw = localStorage.getItem(DISMISSED_KEY);
    if (!raw) return [];
    const entries = JSON.parse(raw);
    // Prune expired entries
    const now = Date.now();
    const valid = entries.filter((e) => now - e.ts < DISMISS_TTL_MS);
    if (valid.length !== entries.length) {
      localStorage.setItem(DISMISSED_KEY, JSON.stringify(valid));
    }
    return valid;
  } catch { return []; }
}

function saveDismissed(list) {
  localStorage.setItem(DISMISSED_KEY, JSON.stringify(list));
}

function addDismissKeys(prev, keys) {
  const now = Date.now();
  const existing = new Set(prev.map((e) => e.key));
  const novel = keys.filter((k) => !existing.has(k)).map((k) => ({ key: k, ts: now }));
  return [...prev, ...novel];
}

function timeAgo(ts) {
  const diff = Math.floor(Date.now() / 1000) - ts;
  if (diff < 60) return "now";
  if (diff < 3600) return `${Math.floor(diff / 60)}m`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h`;
  return `${Math.floor(diff / 86400)}d`;
}

export default function NotificationBell() {
  const navigate = useNavigate();
  const { address: walletAddress } = useWallet();
  const sw = useSharedWorker();
  const [anomalies, setAnomalies] = useState([]);
  const [warnings, setWarnings] = useState([]);
  const [exhaustionOpps, setExhaustionOpps] = useState([]);
  const [marketSetups, setMarketSetups] = useState([]);
  const [insights, setInsights] = useState([]);
  const [convergence, setConvergence] = useState([]);
  const [unusual, setUnusual] = useState([]);
  const [tab, setTabState] = useState(readTab);
  const setTab = k => { setTabState(k); try { localStorage.setItem(TAB_KEY, k); } catch { /* private mode */ } };
  const [open, setOpen] = useState(false);
  const [dismissed, setDismissedState] = useState(getDismissed);
  const panelRef = useRef(null);

  // --- Dismiss helpers (localStorage with 4h TTL) ---
  const dismiss = (key) => {
    const next = addDismissKeys(dismissed, [key]);
    setDismissedState(next);
    saveDismissed(next);
  };

  const dismissMany = (keys) => {
    const next = addDismissKeys(dismissed, keys);
    setDismissedState(next);
    saveDismissed(next);
  };

  // Dismiss all: the open tab only.
  const clearAll = groups => dismissMany(groups.flatMap(g => g.keys));


  const setupFilter = "HIGH";
  const [showAll, setShowAll] = useState(false);
  const [openGroup, setOpenGroup] = useState(null);     // group whose supporting updates are expanded

  // ── SharedWorker integration ──────────────────────────────────────────────

  // Forward wallet address to worker
  useEffect(() => {
    if (sw.supported) sw.setWallet(walletAddress || "");
  }, [sw.supported, sw.setWallet, walletAddress]);

  // Forward setupFilter to worker
  useEffect(() => {
    if (sw.supported) {
      const score = setupFilter === "HIGH" ? 3 : setupFilter === "MED" ? 2 : 0;
      sw.setNotifParams(score);
    }
  }, [sw.supported, sw.setNotifParams, setupFilter]);

  // Apply worker notif-data updates
  useEffect(() => {
    if (!sw.supported || !sw.notifData) return;
    const d = sw.notifData;
    setAnomalies(d.anomalies || []);
    setWarnings(d.warnings || []);
    setExhaustionOpps(d.exhaustionOpps || []);
    setMarketSetups(d.marketSetups || []);
  }, [sw.supported, sw.notifData]);

  // ── WebSocket real-time anomalies (instant push, no polling delay) ──────────

  const wsRef = useWebSocket();

  // Merge WebSocket anomalies as they arrive
  useEffect(() => {
    if (!wsRef.connected || !wsRef.anomalies || wsRef.anomalies.length === 0) return;
    setAnomalies((prev) => {
      const existingKeys = new Set(prev.map((a) => a.dedup_key));
      const novel = wsRef.anomalies.filter((a) => a.dedup_key && !existingKeys.has(a.dedup_key));
      return [...novel, ...prev];
    });
  }, [wsRef.connected, wsRef.anomalies]);

  // Capture proactive assistant insights
  useEffect(() => {
    if (!wsRef.insight) return;
    const key = `insight:${Math.floor(wsRef.insight.timestamp)}`;
    setInsights((prev) => {
      if (prev.some((i) => i.key === key)) return prev;
      return [{ ...wsRef.insight, key }, ...prev].slice(0, 10);
    });
  }, [wsRef.insight]);

  // ── Fallback data fetching (when SharedWorker unavailable) ────────────────

  const fetchAnomalies = useCallback(async () => {
    if (sw.supported) return;
    try {
      const res = await fetch(`${API_BASE}/api/notifications/anomalies`);
      if (!res.ok) return;
      const data = await res.json();
      setAnomalies(data.anomalies || []);
    } catch (_) {}
  }, [sw.supported]);

  const fetchWarnings = useCallback(async () => {
    if (sw.supported) return;
    if (!walletAddress) {
      setWarnings([]);
      return;
    }
    try {
      const res = await fetch(`${API_BASE}/api/notifications/position-warnings?address=${walletAddress}`);
      if (!res.ok) return;
      const data = await res.json();
      setWarnings(data.warnings || []);
    } catch (_) {}
  }, [walletAddress, sw.supported]);

  const fetchExhaustionOpps = useCallback(async () => {
    if (sw.supported) return;
    try {
      const url = walletAddress
        ? `${API_BASE}/api/notifications/exhaustion-opportunities?address=${walletAddress}`
        : `${API_BASE}/api/notifications/exhaustion-opportunities`;
      const res = await fetch(url);
      if (!res.ok) return;
      const data = await res.json();
      setExhaustionOpps(data.opportunities || []);
    } catch (_) {}
  }, [walletAddress, sw.supported]);

  const fetchMarketSetups = useCallback(async () => {
    if (sw.supported) return;
    try {
      const score = setupFilter === "HIGH" ? 3 : setupFilter === "MED" ? 2 : 0;
      const url = walletAddress
        ? `${API_BASE}/api/notifications/market-setups?address=${walletAddress}&min_score=${score}`
        : `${API_BASE}/api/notifications/market-setups?min_score=${score}`;
      const res = await fetch(url);
      if (!res.ok) return;
      const data = await res.json();
      setMarketSetups(data.setups || []);
    } catch (_) {}
  }, [walletAddress, setupFilter, sw.supported]);

  // Unusual moves of the last 24 hours (price shocks, swings, extreme funding, open-interest jumps),
  // checked once a minute on the server; polled directly while the tab is visible.
  useEffect(() => {
    const load = () => fetch(`${API_BASE}/api/notifications/unusual`)
      .then(r => (r.ok ? r.json() : null)).then(d => d && setUnusual(d.items || [])).catch(() => {});
    load();
    return pollWhileVisible(load, 60_000);
  }, []);

  // The spike shorts' forward test (backend spike_log.py), read when the bell opens.
  const [spikes, setSpikes] = useState(null);
  useEffect(() => {
    if (!open) return;
    fetch(`${API_BASE}/api/spike-log`).then(r => (r.ok ? r.json() : null)).then(d => d?.shorts && setSpikes(d)).catch(() => {});
  }, [open]);

  // Profitable traders converging on a coin: found once per wallet sweep (~30 min), polled directly
  useEffect(() => {
    const load = () => fetch(`${API_BASE}/api/notifications/convergence`)
      .then(r => (r.ok ? r.json() : null)).then(d => d && setConvergence(d.items || [])).catch(() => {});
    load();
    return pollWhileVisible(load, 300_000);
  }, []);

  // Fallback polling — only runs when SharedWorker unavailable
  useEffect(() => {
    if (sw.supported) return;
    fetchAnomalies();
    fetchWarnings();
    fetchExhaustionOpps();
    fetchMarketSetups();
    return pollWhileVisible(() => {
      fetchAnomalies(); fetchWarnings(); fetchExhaustionOpps(); fetchMarketSetups();
    }, 60_000);
  }, [sw.supported, fetchAnomalies, fetchWarnings, fetchExhaustionOpps, fetchMarketSetups]);

  useEffect(() => {
    if (!open) return;
    const handler = (e) => {
      if (panelRef.current && !panelRef.current.contains(e.target)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [open]);

  // --- Filtered lists ---
  const all = notificationDigest({warnings, anomalies, setups:marketSetups, opportunities:exhaustionOpps, insights, convergence, unusual}, new Set(dismissed.map(x=>x.key)));
  const tabs = splitTabs(all);
  const digest = tabs[tab];
  const count = tabs.unusual.length;             // the bell counts unusual moves and position risks only
  const shown = showAll ? digest : digest.slice(0, 8);
  const important = shown.filter(g => g.priority < 10);        // position risks and critical market changes
  const more = shown.filter(g => g.priority >= 10);
  const goToCoin = symbol => {
    setOpen(false);
    navigate(`/scanner/${encodeURIComponent(symbol)}`);
  };
  const row = group => {
    const base = group.symbol ? getBaseSymbol(group.symbol) : null;
    const ago = group.timestamp > 0 ? (timeAgo(group.timestamp) === "now" ? "Just now" : `${timeAgo(group.timestamp)} ago`) : null;
    const summary = group.entries[0].summary;
    const expanded = openGroup === group.key;
    const title = group.title.charAt(0).toUpperCase() + group.title.slice(1);
    return <li key={group.key} className="notif-row" data-severity={group.severity || undefined}>
      <button type="button" className="notif-main" disabled={!group.symbol} onClick={() => group.symbol && goToCoin(group.symbol)}
        aria-label={`${base ? `${base}: ` : ""}${title}. ${summary}${group.symbol ? ". Open the coin page" : ""}`}>
        <span className="notif-logo" aria-hidden="true">
          {base ? <TokenLogo symbol={group.symbol.includes("/") ? group.symbol : `${base}/USDT`} size={36} /> : <span className="notif-logo-fallback">{group.category.charAt(0)}</span>}
        </span>
        <span className="notif-text">
          <span className="notif-title">{base && <b>{base}</b>}{base ? " · " : ""}{title}</span>
          <span className="notif-summary">{summary}</span>
          <span className="notif-meta">{group.category}{ago ? ` · ${ago}` : ""}</span>
        </span>
      </button>
      <button type="button" className="notif-dismiss" onClick={() => dismissMany(group.keys)} aria-label={`Dismiss ${base || title}`} title="Dismiss">
        <svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" /></svg>
      </button>
      {group.entries.length > 1 && <button type="button" className="notif-updates" aria-expanded={expanded}
        onClick={() => setOpenGroup(expanded ? null : group.key)}>{expanded ? "Hide updates" : `${group.entries.length} updates`}</button>}
      {expanded && <ul className="notif-entries">{group.entries.map((entry, i) => <li key={entry.key + i}>{entry.text}</li>)}</ul>}
    </li>;
  };
  return <div ref={panelRef} className="notification-digest">
    <button className="notification-trigger" aria-label={`Notifications, ${count} unusual`} aria-expanded={open} onClick={()=>setOpen(!open)}>
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M10 21h4"/></svg>
      {count > 0 && <span>{count}</span>}
    </button>
    {open && <section className="notification-panel" aria-label="Notifications" onKeyDown={e=>{if(e.key==='Escape')setOpen(false)}}>
      <header className="notif-head">
        <h2>Notifications</h2>
        {digest.length > 0 && <button type="button" onClick={() => clearAll(digest)}>Dismiss all</button>}
      </header>
      <div className="notif-tabs"><Tabs small label="Notifications" value={tab} onChange={k => { setTab(k); setShowAll(false); }}
        items={TABS.map(t => ({ ...t, label: tabs[t.key].length ? `${t.label} ${tabs[t.key].length}` : t.label }))} /></div>
      {important.length > 0 && <><h3 className="notif-section">Needs attention</h3><ul className="notif-list">{important.map(row)}</ul></>}
      {more.length > 0 && <><h3 className="notif-section">{important.length ? "More updates" : "Updates"}</h3><ul className="notif-list">{more.map(row)}</ul></>}
      {!digest.length && <p className="notif-empty">{tab === "unusual" ? "Nothing unusual in the last 24 hours." : "No setups right now."}</p>}
      {digest.length > 8 && <button type="button" className="notif-more" onClick={()=>setShowAll(!showAll)}>{showAll ? "Show fewer" : `Show all ${digest.length}`}</button>}
      {tab === "unusual" && spikes && <p className="notif-spikes">
        <span>Spike shorts logged <b>{spikes.shorts.n}</b> of {spikes.target}{spikes.shorts.n > 0 && <> · average <b>{spikes.shorts.mean >= 0 ? "+" : "\u2212"}{Math.abs(spikes.shorts.mean * 100).toFixed(1)}%</b></>}</span>
        <HelpTip title="Spike shorts" width={320}>
          <p>Each time a Hyperliquid perp closes an hour 20% or more higher, Reflex records what a short from the next hour, held 24 hours, returned after costs and funding. No order is placed.</p>
          <p>It is judged once, at {spikes.target} spikes. Until then it is context, not a signal.</p>
        </HelpTip>
      </p>}
    </section>}
  </div>;
}
