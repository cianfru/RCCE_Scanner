"""
The forward record of 20% hours on Hyperliquid's perps and what a trade against each would have
returned (docs/reviews/spike-short-forward-test.md). Nothing is traded, real or paper.

Once a day, after 01:00 UTC, each coin's finished 1-hour candles since its last reading are read
back from Hyperliquid and scored with the study's own rules (research/shock_reversal.py). Because
candles are read back, a restart or an outage loses nothing: each coin keeps its own cursor and
catches up. Cost: two requests a coin a day, on the lowest-priority share of the request budget.

Store: spike_log.db on the data volume (a few hundred bytes a coin a day).
"""
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import time
from pathlib import Path
from statistics import mean, median
from typing import Awaitable, Callable, List, Optional

from research import shock_reversal as sr

logger = logging.getLogger(__name__)

HOUR, DAY = 3600, 86400
START = sr.ts("2026-12-24")
TARGET, BAR_P = 40, 0.01
LOOKBACK = 10 * DAY                  # history, volume and quiet-time rules reach back 7 days
CHECK_S = 1800
INFO_URL = "https://api.hyperliquid.xyz/info"

_dir = Path(os.environ["RAILWAY_VOLUME_MOUNT_PATH"]) if os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") \
    else Path(__file__).resolve().parent / "data"
PATH = _dir / "spike_log.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS spikes (
    coin TEXT, t INTEGER, side INTEGER, move REAL, volume REAL, funding REAL, entry REAL,
    net REAL, worst REAL, liquidated INTEGER, net_stop30 REAL, PRIMARY KEY (coin, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ordinary (coin TEXT, t INTEGER, net REAL, PRIMARY KEY (coin, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cursors (coin TEXT PRIMARY KEY, upto INTEGER, last_candle INTEGER) WITHOUT ROWID;
"""

Post = Callable[[dict, int], Awaitable[object]]


def connect(path: Optional[Path] = None) -> sqlite3.Connection:
    p = path or PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p)
    c.executescript(_SCHEMA)
    return c


def settled(now: float) -> int:
    """Entries up to this midnight have had their 24 hours, with an hour to spare."""
    return int((now - 25 * HOUR) // DAY * DAY)


def score(coin: str, candles: list, prints: list, after: int, upto: int, last: Optional[int]):
    """(spikes, ordinary shorts) entered in (after, upto]. ``last``: the coin's last counted entry."""
    k = sr.Coin(candles, [(t, r) for t, r, _ in prints])
    hourly = [r / h for _, r, h in sorted(prints)]
    spikes = []
    for i, x in enumerate(k.c[:-1]):
        m, t = sr.move(x), k.c[i + 1][0]
        if not after < t <= upto or abs(m) < sr.SHOCK - 1e-12 or not k.eligible(i) \
                or (last is not None and t - last < sr.GAP_H * HOUR):
            continue
        side = -1 if m > 0 else 1
        r = sr.trade(k, i + 1, side)
        spikes.append((coin, t, side, m, k.vol[i] - k.vol[i - 24], sr.rate_before(k, x[0] + HOUR, hourly), k.c[i + 1][1],
                       r["net"], r["worst"], int(r["liquidated"]), sr.trade(k, i + 1, side, stop=.30)["net"]))
        last = t
    plain = [(coin, k.c[i][0], sr.trade(k, i, -1)["net"]) for i in sr.ordinary(k, upto + sr.TAIL_H * HOUR)
             if after < k.c[i][0] <= upto]
    return spikes, plain


async def read_coin(c: sqlite3.Connection, post: Post, coin: str, upto: int, now: float) -> int:
    row = c.execute("SELECT upto FROM cursors WHERE coin=?", (coin,)).fetchone()
    after = row[0] if row else START - 1
    if after >= upto:
        return 0
    a = after - LOOKBACK
    raw = await post({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1h", "startTime": a * 1000,
                                                      "endTime": int(now * 1000)}}, 20 + int(now - a) // HOUR // 60)
    cs = sorted({(int(x["t"]) // 1000, float(x["o"]), float(x["h"]), float(x["l"]), float(x["c"]),
                  float(x["v"]) * float(x["c"])) for x in raw if int(x["t"]) // 1000 + HOUR <= now})
    prints, s = [], (after - DAY) * 1000
    while cs:
        got = await post({"type": "fundingHistory", "coin": coin, "startTime": s, "endTime": int(now * 1000)},
                         20 + min(500, int(now - s / 1000) // HOUR) // 20)
        prints += [(int(x["time"]) // 60000 * 60, float(x["fundingRate"]), 1.0) for x in got]
        if len(got) < 500:
            break
        s = int(got[-1]["time"]) + 1
    last = c.execute("SELECT MAX(t) FROM spikes WHERE coin=?", (coin,)).fetchone()[0]
    spikes, plain = score(coin, cs, prints, after, upto, last) if cs else ([], [])
    with c:
        c.executemany("INSERT OR IGNORE INTO spikes VALUES (?,?,?,?,?,?,?,?,?,?,?)", spikes)
        c.executemany("INSERT OR IGNORE INTO ordinary VALUES (?,?,?)", plain)
        c.execute("INSERT OR REPLACE INTO cursors VALUES (?,?,?)", (coin, upto, cs[-1][0] if cs else None))
    return len(spikes)


async def sweep(c: sqlite3.Connection, post: Post, now: float) -> dict:
    """Bring every coin up to the last settled midnight. A coin that fails is tried again next time."""
    upto = settled(now)
    if upto < START:
        return {"new": 0, "failed": 0}
    meta = await post({"type": "meta"}, 20)
    seen = {r[0]: r[1] for r in c.execute("SELECT coin, last_candle FROM cursors")}
    new = failed = 0
    for u in meta["universe"]:
        coin = u["name"]
        # A delisted coin is followed until its open trades have settled.
        if u.get("isDelisted") and (seen.get(coin) or 0) < now - 4 * DAY:
            continue
        try:
            new += await read_coin(c, post, coin, upto, now)
        except Exception as exc:
            failed += 1
            logger.debug("spike log: %s failed: %s", coin, exc)
    return {"new": new, "failed": failed}


def _tally(xs: List[float]) -> dict:
    return {"n": len(xs), "mean": mean(xs) if xs else None, "median": median(xs) if xs else None,
            "wins": sum(x > 0 for x in xs)}


def status(c: sqlite3.Connection) -> dict:
    cols = ("coin", "t", "side", "move", "volume", "funding", "entry", "net", "worst", "liquidated", "net_stop30")
    rows = [dict(zip(cols, r)) for r in c.execute(f"SELECT {','.join(cols)} FROM spikes ORDER BY t, coin")]
    up = [r for r in rows if r["side"] < 0]
    first = up[:TARGET]
    out = {"target": TARGET, "since": START, "shorts": _tally([r["net"] for r in first]),
           "longs": _tally([r["net"] for r in rows if r["side"] > 0]), "verdict": None, "spikes": rows[::-1][:100]}
    if len(first) == TARGET:
        coins, end = {r["coin"] for r in first}, first[-1]["t"]
        comp = [r[1] for r in c.execute("SELECT coin, net FROM ordinary WHERE t<=?", (end,)) if r[0] in coins]
        nets = [r["net"] for r in first]
        p = sr.boot_p(first)
        cond = {"mean": mean(nets) > 0 and p <= BAR_P, "median": median(nets) > 0,
                "comparison": bool(comp) and mean(nets) > mean(comp),
                "halves": min(mean(nets[:TARGET // 2]), mean(nets[TARGET // 2:])) > 0}
        out["verdict"] = {"met": all(cond.values()), "conditions": cond, "p": p, "comparison_mean": mean(comp) if comp else None}
    return out


async def run() -> None:
    import aiohttp
    import hl_calls
    await asyncio.sleep(600)
    done = 0
    while True:
        now = time.time()
        if settled(now) > done:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
                    async def post(body: dict, weight: int):
                        await hl_calls.acquire("cohorts", body["type"], weight)
                        async with session.post(INFO_URL, json=body) as r:
                            if r.status == 429:
                                hl_calls.rate_limited("cohorts")
                            r.raise_for_status()
                            return await r.json()
                    c = connect()
                    try:
                        got = await sweep(c, post, now)
                    finally:
                        c.close()
                logger.info("spike log: %d new, %d coins to retry", got["new"], got["failed"])
                if not got["failed"]:
                    done = settled(now)
            except Exception as exc:
                logger.warning("spike log: sweep failed: %s", exc)
        await asyncio.sleep(CHECK_S)
