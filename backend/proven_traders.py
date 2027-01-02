"""
proven_traders.py
~~~~~~~~~~~~~~~~~
A steady list of large, proven Hyperliquid traders and how they lean: the rules (proven_service.py runs them).

Who: Hyperliquid's own leaderboard, all-time profit of $1M or more, a $500K account, active this month, market
makers and accounts that trade almost non-stop removed, and real money in perps. Ranked by all-time profit, at most
SIZE. Reviewed every 30 days: a member leaves only after failing two reviews in a row, so the group's readings do not
step every day.

What counts: a trader's position in one coin of $100K or more, after taking off what the same wallet holds of that
coin on spot or staked (hl_hedges: a covered short is a funding trade). Smaller positions are ignored.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

MIN_ALL_TIME_PNL = 1_000_000
MIN_ACCOUNT = 500_000
MAX_TURNOVER = 100            # monthly volume over account value: above it a market maker, as in the other lists
MIN_PERP = 100_000            # perp equity, or the largest position
MAX_POSITIONS = 25            # more at once: a market maker or a vault
MIN_POSITION = 100_000
NONSTOP_TRADES = 2_000         # the first 2,000 trades of the past NONSTOP_BACK_S (the most one request returns)
NONSTOP_BACK_S = 30 * 86400    # made in under NONSTOP_S: a bot or a hedging desk
NONSTOP_S = 6 * 86400
SIZE = 160
REVIEW_EVERY_S = 30 * 86400
MISSES_TO_LEAVE = 2
MIN_UNCOVERED = 0.2           # as hl_hedges: a short covered for more than 80% is not counted


@dataclass
class Candidate:
    address: str
    account: float
    all_time_pnl: float
    month_volume: float
    perp_equity: float = 0.0
    largest_position: float = 0.0
    n_positions: int = 0
    nonstop: bool = False


def on_leaderboard(c: Candidate) -> bool:
    """The rules the leaderboard alone can answer: only these wallets need a position reading."""
    return (c.all_time_pnl >= MIN_ALL_TIME_PNL and c.account >= MIN_ACCOUNT
            and 0 < c.month_volume <= MAX_TURNOVER * c.account)


def passes(c: Candidate) -> bool:
    return on_leaderboard(c) and not c.nonstop and c.n_positions <= MAX_POSITIONS and max(c.perp_equity, c.largest_position) >= MIN_PERP


def nonstop(times_ms: List[int]) -> bool:
    """times_ms: the trades of one request that starts NONSTOP_BACK_S ago, oldest first."""
    return len(times_ms) >= NONSTOP_TRADES and max(times_ms) - min(times_ms) < NONSTOP_S * 1000


def review(members: Dict[str, int], candidates: Iterable[Candidate], size: int = SIZE,
           unread: Iterable[str] = ()) -> Dict[str, int]:
    """One monthly review. members: address -> reviews failed in a row. Returns the new list: members that pass
    (0) or have not yet failed MISSES_TO_LEAVE times, then the best newcomers by all-time profit up to ``size``.
    unread: wallets whose reading failed this time; a member among them stays as it was."""
    good = {c.address: c for c in candidates if passes(c)}
    out, skip = {}, set(unread)
    for a, misses in members.items():
        m = misses if a in skip else 0 if a in good else misses + 1
        if m < MISSES_TO_LEAVE:
            out[a] = m
    for c in sorted(good.values(), key=lambda c: -c.all_time_pnl):
        if len(out) >= size:
            break
        out.setdefault(c.address, 0)
    return out


def book(positions: Iterable[Tuple[str, float, float]], held: Optional[Dict[str, float]] = None,
         floor: float = MIN_POSITION) -> Dict[str, float]:
    """(coin, signed size, price) -> coin: signed dollars, as counted."""
    out = {}
    for coin, size, price in positions:
        if size < 0 and held and held.get(coin, 0.0) > 0:
            left = max(0.0, 1.0 - held[coin] / -size)
            if left < MIN_UNCOVERED:
                continue
            size *= left
        usd = size * price
        if abs(usd) >= floor:
            out[coin] = out.get(coin, 0.0) + usd
    return out


def tally(books: Iterable[Dict[str, float]]) -> Dict[str, List[float]]:
    """coin -> [traders long, traders short, dollars long, dollars short]. "" is the whole market: there a trader is
    long or short by the sum of their book, and the dollars are every position's."""
    out: Dict[str, List[float]] = {"": [0, 0, 0.0, 0.0]}
    for b in books:
        net = sum(b.values())
        if net:
            out[""][0 if net > 0 else 1] += 1
        for coin, usd in b.items():
            row = out.setdefault(coin, [0, 0, 0.0, 0.0])
            side = 0 if usd > 0 else 1
            row[side] += 1
            row[2 + side] += abs(usd)
            out[""][2 + side] += abs(usd)
    return out


def size_at(fills: List[Tuple[int, float]], now_size: float, t_ms: int) -> float:
    """A wallet's position in one coin at a past time. fills: (time, position just before the fill), oldest first:
    the first fill after ``t_ms`` says what was held until then; with none, it is today's position."""
    lo, hi = 0, len(fills)
    while lo < hi:
        mid = (lo + hi) // 2
        if fills[mid][0] > t_ms:
            hi = mid
        else:
            lo = mid + 1
    return fills[lo][1] if lo < len(fills) else now_size
