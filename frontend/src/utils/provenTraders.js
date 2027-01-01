// Pure helpers for the proven-traders view. A reading is [ts, traders long, traders short, $ long, $ short].
export const share = (a, b) => (a + b > 0 ? a / (a + b) : null);
export const pct = v => (v == null ? "—" : `${Math.round(v * 100)}%`);

export const inRange = (points, days) => {
  const last = points[points.length - 1]?.[0];
  return last == null ? [] : points.filter(p => p[0] >= last - days * 86400);
};

// Traders net long now and at the start of the range: shown as it was, no percentages of small counts.
export const change = points => (points.length < 2 ? null : { from: [points[0][1], points[0][2]], ts: points[0][0] });

// Coins most traders hold first; a coin held by fewer than `min` traders says little and is left out.
export const coinRows = (coins, days, min = 5) => Object.entries(coins)
  .map(([coin, points]) => { const now = points[points.length - 1]; const then = inRange(points, days)[0];
    return { coin, long: now[1], short: now[2], longUsd: now[3], shortUsd: now[4], wasLong: then[1], wasShort: then[2] }; })
  .filter(r => r.long + r.short >= min)
  .sort((a, b) => b.long + b.short - (a.long + a.short) || b.longUsd + b.shortUsd - (a.longUsd + a.shortUsd));

export const signed = n => (n > 0 ? `+${n}` : n < 0 ? `−${-n}` : "0");
