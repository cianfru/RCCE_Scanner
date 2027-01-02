"""
trade_market.py
~~~~~~~~~~~~~~~
Closed trades grouped by where the market stood when each was opened: BTC over or under its weekly band, and inside
or outside a broad uptrend (55% of coins or more in uptrend). Describes trades already closed.

A trade counts under the last day that had closed before it was opened, so nothing known later is used. Trades whose
opening is older than the fills on hand are left out (their PnL is incomplete).
"""
from __future__ import annotations

from typing import Dict, List, Optional

MAX_GAP_DAYS = 3                # a day missing from the record: the state of up to this many days before it

ROWS = ("btc_over", "btc_under", "broad_on", "broad_off")

_cache: Dict[tuple, Dict[int, dict]] = {}


def states(days: List[list]) -> Dict[int, dict]:
    """{day: {"btc": "btc_over" | "btc_under" | None, "broad": "broad_on" | "broad_off"}} as known at that day's close."""
    import market_history as mh
    key = (len(days), days[-1][0]) if days else (0, 0)
    hit = _cache.get(key)
    if hit is None:
        band, runs = mh.btc_band(days), mh.run_state_at_close(days)
        side = {"holding": "btc_over", "below": "btc_under", None: None}
        hit = {d[0]: {"btc": side[mh._btc_side(d, band)], "broad": f"broad_{runs[d[0]][0]}"} for d in days}
        _cache.clear()
        _cache[key] = hit
    return hit


def state_before(by_day: Dict[int, dict], t: float) -> Optional[dict]:
    """The state at the last close before time t (seconds)."""
    last = int(t // 86400) - 1
    return next((by_day[d] for d in range(last, last - MAX_GAP_DAYS - 1, -1) if d in by_day), None)


def by_market(closed: List[dict], days: List[list]) -> dict:
    """{"n": trades placed, "rows": [{"key", "long": {n, wins, pnl} | None, "short": ...}]}."""
    by_day = states(days)
    cells: Dict[tuple, dict] = {}
    placed = 0
    for tr in closed:
        if tr.get("partial") or not tr.get("opened_at"):
            continue
        st = state_before(by_day, tr["opened_at"])
        if st is None:
            continue
        placed += 1
        for key in st.values():
            if key is None:
                continue
            c = cells.setdefault((key, tr["side"]), {"n": 0, "wins": 0, "pnl": 0.0})
            c["n"] += 1
            c["wins"] += tr["pnl"] > 0
            c["pnl"] += tr["pnl"]
    for c in cells.values():
        c["pnl"] = round(c["pnl"], 2)
    return {"n": placed, "rows": [{"key": key, "long": cells.get((key, "long")), "short": cells.get((key, "short"))}
                                  for key in ROWS]}
