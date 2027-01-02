// The coin chart's candles. A page can ask for them before the chart itself is on screen, and the two share one
// request; an answer is kept for a minute, so going back to a coin or timeframe draws at once.
const API_BASE = import.meta.env?.VITE_API_URL || "http://localhost:8000";

// 1H: 25 days, read on demand. 4H: about 100 days. 1D: enough for the 200-day average and the visible range.
export const CHART_LIMIT = { "1h": 600, "4h": 600, "1d": 500 };
const KEEP_MS = 60_000;
const MAX_KEPT = 6;
// A server that is restarting drops the connection or answers 502/504 for a few seconds.
const RETRY_MS = [1500, 4000, 8000];

const kept = new Map();      // "symbol|tf" -> { at, promise }

// The market a coin page's address names, before the scanner's list is in. Null where the list has to say
// (a spot pair without its quote, a market of another exchange).
export function addressSymbol(urlSymbol, marketKind) {
  const s = (urlSymbol || "").toUpperCase();
  if (!s || s.includes(":")) return null;
  if (s.includes("/")) return s;
  return marketKind === "spot" ? null : `${s}/USDT`;
}

async function read(url, fetcher, wait) {
  for (let attempt = 0; ; attempt++) {
    let res = null;
    try { res = await fetcher(url); } catch (e) { if (attempt >= RETRY_MS.length) throw e; }
    if (res && !((res.status === 502 || res.status === 504) && attempt < RETRY_MS.length)) {
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof body.detail === "string" ? body.detail : `Chart unavailable (${res.status})`);
      return body;
    }
    await wait(RETRY_MS[attempt]);
  }
}

export function loadChart(symbol, tf, { fetcher = (...a) => fetch(...a), now = Date.now(), wait = ms => new Promise(r => setTimeout(r, ms)) } = {}) {
  const key = `${symbol}|${tf}`;
  const hit = kept.get(key);
  if (hit && now - hit.at < KEEP_MS) return hit.promise;
  const promise = read(`${API_BASE}/api/chart/${encodeURIComponent(symbol)}?timeframe=${tf}&limit=${CHART_LIMIT[tf]}`, fetcher, wait);
  kept.delete(key);
  kept.set(key, { at: now, promise });
  promise.catch(() => { if (kept.get(key)?.promise === promise) kept.delete(key); });   // a failure is asked again
  while (kept.size > MAX_KEPT) kept.delete(kept.keys().next().value);
  return promise;
}
