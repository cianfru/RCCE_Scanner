// One set of definitions for the groups of wallets the app names: the tracked list (profitable
// traders, large accounts; rebuilt daily from the Hyperliquid leaderboard) and the proven traders
// (reviewed every 30 days). Copy only: what each group is, never what it means next.

const n = v => (v ? Number(v).toLocaleString("en-US") : null);    // 0: lists not built yet, so unknown

// counts: /api/hyperlens/status ({ money_printer_count, smart_money_count, elite_count }), optional.
export function groupDefinitions(counts = {}) {
  const mp = n(counts.money_printer_count), sm = n(counts.smart_money_count), elite = n(counts.elite_count);
  return {
    profitable: `Profitable traders: Hyperliquid wallets up 30%+ and $10K+ over the last month and not down before it; up to 600, best monthly return first${mp ? ` (${mp} on the list now)` : ""}. Rebuilt daily.`,
    large: `Large accounts: ${sm ? `${sm} ` : "about 60 "}Hyperliquid accounts of $1M and up: the profitable traders among the 300 largest accounts${elite ? ` (${elite} now)` : ""}, then the largest of the rest, whose profit is not checked.`,
    tracked: `All tracked wallets: both lists together${mp && sm ? `, ${n(Number(counts.money_printer_count) + Number(counts.smart_money_count) - Number(counts.elite_count || 0))} wallets` : ""}.`,
    proven: "Proven traders: about 160 accounts of $500K and up that have made $1M or more over their whole history, near non-stop traders left out. Reviewed every 30 days, so the list stays steady; only positions of $100K or more count.",
    netting: "A short covered by the same coin held on Hyperliquid is a funding trade, not a bet on price, and is left out. Hedges on other exchanges cannot be seen.",
  };
}

// The groups on a coin page's long/short chart, in display order.
export const COIN_GROUPS = [
  { key: "profitable", name: "Profitable traders", short: "Profitable", sub: "best monthly return" },
  { key: "proven", name: "Proven traders", short: "Proven", sub: "$1M+ made all time" },
];
