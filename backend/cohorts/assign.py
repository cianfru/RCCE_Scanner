"""Cohort rules and per-snapshot aggregation. No I/O.

Equity cohorts use *perp* equity from clearinghouseState (the leaderboard's account
value includes spot, vaults and staking: for 37 of 40 sampled wallets it differed by
more than 10%). PnL cohorts use the leaderboard's all-time PnL.

Who is counted (see on_record): smart money, $100K+ all-time PnL with $10K+ perp equity, and
whales, $1M+ perp equity. They are the Market page's daily record (wallet_history.py).
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

INF = math.inf
EQUITY_COHORTS = (
    ("Shrimp", 0, 250), ("Fish", 250, 10e3), ("Dolphin", 10e3, 50e3), ("Apex Predator", 50e3, 100e3),
    ("Small Whale", 100e3, 500e3), ("Whale", 500e3, 1e6), ("Tidal Whale", 1e6, 5e6), ("Leviathan", 5e6, INF),
)
PNL_COHORTS = (
    ("Giga-Rekt", -INF, -1e6), ("Full Rekt", -1e6, -100e3), ("Semi-Rekt", -100e3, -10e3), ("Exit Liquidity", -10e3, 0),
    ("Humble Earner", 0, 10e3), ("Grinder", 10e3, 100e3), ("Smart Money", 100e3, 1e6), ("Money Printer", 1e6, INF),
)
WHALE_EQUITY = 100e3
PROVEN_PNL = 100e3
PROVEN_MIN_EQUITY = 10e3
RECORD = {("equity", "Tidal Whale"), ("equity", "Leviathan"), ("pnl", "Smart Money"), ("pnl", "Money Printer")}
RECORD_MIN_EQUITY = 1e6       # the two equity cohorts above start here
YOUNG_S = 24 * 3600
MAX_POSITIONS = 25            # more concurrent positions than this: market maker / vault, excluded


def _pick(table, value: Optional[float]) -> Optional[str]:
    if value is None:
        return None
    for name, lo, hi in table:
        if lo <= value < hi:
            return name
    return table[0][0] if value < table[0][1] else None


def on_record(perp_equity: float, all_time_pnl: Optional[float]) -> bool:
    """Smart money or a whale: counted in the daily record."""
    return perp_equity >= RECORD_MIN_EQUITY or (
        all_time_pnl is not None and all_time_pnl >= PROVEN_PNL and perp_equity >= PROVEN_MIN_EQUITY)


def can_be_on_record(account_value: float, all_time_pnl: Optional[float]) -> bool:
    """From the leaderboard alone: perp equity is part of its account value."""
    return on_record(account_value, all_time_pnl)


def in_focus(perp_equity: float, all_time_pnl: Optional[float]) -> bool:
    """A large perp account or a proven trader: one whose equity is checked again before it joins
    HyperLens's list on a reading that is hours old (sweeper.confirm_equities)."""
    return perp_equity >= WHALE_EQUITY or (
        all_time_pnl is not None and all_time_pnl >= PROVEN_PNL and perp_equity >= PROVEN_MIN_EQUITY)


def equity_cohort(perp_equity: Optional[float]) -> Optional[str]:
    return _pick(EQUITY_COHORTS, max(0.0, perp_equity) if perp_equity is not None else None)


def pnl_cohort(all_time_pnl: Optional[float]) -> Optional[str]:
    return _pick(PNL_COHORTS, all_time_pnl)


@dataclass
class Position:
    coin: str
    usd: float                 # mark value, always positive
    long: bool
    first_seen: float
    size: float = 0.0          # coin quantity, always positive (0 on readings stored before it was kept)


@dataclass
class WalletState:
    address: str
    equity: float              # perp account value
    all_time_pnl: Optional[float]
    positions: List[Position] = field(default_factory=list)


def _bias(long_usd: float, short_usd: float) -> Optional[float]:
    total = long_usd + short_usd
    return round((long_usd - short_usd) / total, 4) if total > 0 else None


class _Acc:
    __slots__ = ("wallets", "positioned", "long_usd", "short_usd", "young_long", "young_short",
                 "equity_positioned", "levs", "long_wallets", "short_wallets")

    def __init__(self):
        self.wallets = self.positioned = self.long_wallets = self.short_wallets = 0
        self.long_usd = self.short_usd = self.young_long = self.young_short = self.equity_positioned = 0.0
        self.levs: List[float] = []

    def row(self) -> dict:
        notional = self.long_usd + self.short_usd
        return {
            "wallets": self.wallets, "positioned": self.positioned,
            "positioned_pct": round(100 * self.positioned / self.wallets, 1) if self.wallets else None,
            "long_wallets": self.long_wallets, "short_wallets": self.short_wallets,
            "long_usd": round(self.long_usd), "short_usd": round(self.short_usd),
            "net_usd": round(self.long_usd - self.short_usd),
            "lev_wavg": round(notional / self.equity_positioned, 2) if self.equity_positioned > 0 else None,
            "lev_median": round(statistics.median(self.levs), 2) if self.levs else None,
            "bias": _bias(self.long_usd, self.short_usd),
            "bias_24h": _bias(self.young_long, self.young_short),
        }


def aggregate(states: Iterable[WalletState], now: float, symbols: Iterable[str] = ()) -> List[dict]:
    """Rows for one snapshot: per dimension (equity, pnl) and cohort in RECORD, all markets
    (symbol None) plus each of ``symbols``. Market makers are excluded."""
    acc: Dict[tuple, _Acc] = {}
    keep = set(symbols)

    def get(key):
        a = acc.get(key)
        if a is None:
            a = acc[key] = _Acc()
        return a

    for w in states:
        if len(w.positions) > MAX_POSITIONS:
            continue
        eq = equity_cohort(w.equity)
        cohorts = [k for k in (("equity", eq), ("pnl", pnl_cohort(w.all_time_pnl))) if k in RECORD]
        by_sym: Dict[str, List[Position]] = {}
        for p in w.positions:
            if p.coin in keep:
                by_sym.setdefault(p.coin, []).append(p)
        notional = sum(p.usd for p in w.positions)
        for dim, cohort in cohorts:
            a = get((dim, cohort, None))
            a.wallets += 1
            if w.positions:
                a.positioned += 1
                if w.equity > 0:
                    a.equity_positioned += w.equity
                    a.levs.append(notional / w.equity)
                net = sum(p.usd if p.long else -p.usd for p in w.positions)
                a.long_wallets += net > 0
                a.short_wallets += net < 0
            for p in w.positions:
                young = now - p.first_seen < YOUNG_S
                if p.long:
                    a.long_usd += p.usd
                    a.young_long += p.usd if young else 0.0
                else:
                    a.short_usd += p.usd
                    a.young_short += p.usd if young else 0.0
            for coin, ps in by_sym.items():
                s = get((dim, cohort, coin))
                s.wallets += 1
                s.positioned += 1
                usd = sum(p.usd for p in ps)
                net = sum(p.usd if p.long else -p.usd for p in ps)
                s.long_wallets += net > 0
                s.short_wallets += net < 0
                if w.equity > 0:
                    s.equity_positioned += w.equity
                    s.levs.append(usd / w.equity)
                for p in ps:
                    young = now - p.first_seen < YOUNG_S
                    if p.long:
                        s.long_usd += p.usd
                        s.young_long += p.usd if young else 0.0
                    else:
                        s.short_usd += p.usd
                        s.young_short += p.usd if young else 0.0

    return [{"dimension": dim, "cohort": cohort, "symbol": sym, **a.row()} for (dim, cohort, sym), a in acc.items()]


