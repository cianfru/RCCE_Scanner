// A wallet's closed trades by where the market stood when each was opened (backend trade_market.py).

export const MCOPY = {
  title: "Trades by market",
  long: "Long", short: "Short", won: (w, n) => `${w} of ${n} won`,
  none: "No closed trades in the fills on hand",
  rows: {
    btc_over: "BTC over its weekly band", btc_under: "BTC under its weekly band",
    broad_on: "Broad uptrend", broad_off: "No broad uptrend",
  },
  info: [
    "Closed trades, grouped by the market's state at the last daily close before each was opened. PnL is realised, after fees and before funding.",
    "Weekly band: Bitcoin's 20-week and 21-week averages. Broad uptrend: 55% of coins or more in uptrend, until five days in a row below that.",
    "Each trade counts once in the upper pair and once in the lower pair. From the latest 2,000 fills.",
  ],
};

// Rows with a bar for each side: its length is the PnL's size against the largest one shown. Null without trades.
export function marketRows(byMarket) {
  const rows = (byMarket?.rows || []).filter(r => r.long || r.short);
  if (!rows.length) return null;
  const max = Math.max(...rows.flatMap(r => [r.long, r.short]).filter(Boolean).map(c => Math.abs(c.pnl)), 1e-9);
  const cell = c => (c ? { ...c, width: Math.max(2, Math.round((100 * Math.abs(c.pnl)) / max)), up: c.pnl > 0 } : null);
  return (byMarket.rows || []).map(r => ({ key: r.key, label: MCOPY.rows[r.key], long: cell(r.long), short: cell(r.short) }));
}
