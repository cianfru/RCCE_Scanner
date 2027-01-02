"""
proven_service.py
~~~~~~~~~~~~~~~~~
Runs the proven-traders list (rules: proven_traders.py) and records how it leans.

Once an hour each member's perp positions are read (weight 2 a wallet) and one row is stored: per coin, and for the
whole market, traders and dollars on each side. What members who are short hold on spot or staked is read every
HOLDINGS_S. Every 30 days the list is reviewed against the daily leaderboard download that HyperLens already makes.
All requests draw on the shared Hyperliquid budget at the lowest priority ("cohorts").

The first list and its past 30 days come from seeds/proven_traders_seed.json, rebuilt from that list's own trades:
traders picked knowing they had done well. Those rows are marked rebuilt.

Tables (hyperlens.db): proven_members, proven_reviews, proven_readings. Written through write_later, read in threads.
Descriptive only: signals and the executor do not use any of it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional

import aiohttp

import hl_calls
import hl_hedges
import proven_traders as rules

logger = logging.getLogger(__name__)

URL = "https://api.hyperliquid.xyz/info"
SEED = Path(__file__).parent / "seeds" / "proven_traders_seed.json"
EVERY_S = 3600
MINUTE = 20                       # readings start 20 minutes past the hour: clear of the candle reads at a 4h close
HOLDINGS_S = 4 * 3600
READY_SHARE = 0.95                # a reading that misses more wallets than this is not stored
RETRY_S = 600
REVIEW_RETRY_S = 6 * 3600
BAR_S = 4 * 3600
HOURLY_S = 2 * 86400              # the view: every reading for two days, one per 4h before that
DAYS = 30
KEEP_S = 400 * 86400
MIN_TRADERS = 5                   # coins held by fewer are left out of the view

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS proven_members (address TEXT PRIMARY KEY, misses INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS proven_reviews (ts INTEGER PRIMARY KEY, size INTEGER NOT NULL, joined INTEGER NOT NULL, "
    "left_ INTEGER NOT NULL)",
    "CREATE TABLE IF NOT EXISTS proven_readings (ts INTEGER PRIMARY KEY, rebuilt INTEGER NOT NULL, data TEXT NOT NULL)",
)

_candidates: List[rules.Candidate] = []
_body: Optional[dict] = None
_coins: Dict[str, str] = {}           # coin -> JSON rows of its readings: text, since most are never asked for


def enabled() -> bool:
    return os.environ.get("PROVEN_TRADERS_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")


def body() -> Optional[dict]:
    return _body


def coin_series(coin: str) -> List[list]:
    """One coin's readings as in the view's ``coins``, however few traders hold it; [] before the first reading."""
    text = _coins.get(coin)
    if text is None:                              # none of them held it at any reading
        return [[r[0], 0, 0, 0, 0] for r in _body["market"]] if _body else []
    return json.loads(text)


def note_leaderboard(wallets: Iterable) -> None:
    """HyperLens's TrackedWallet list from its daily download; only the few hundred that could join are kept."""
    global _candidates
    if enabled():
        every = (rules.Candidate(w.address, w.account_value, w.all_time_pnl, w.month_volume) for w in wallets)
        _candidates = [c for c in every if rules.on_leaderboard(c)]


# ---- store -----------------------------------------------------------------------------

def _save_members(conn, members: Dict[str, int], ts: float, before: Iterable[str] = ()) -> None:
    before = set(before)
    conn.execute("DELETE FROM proven_members")
    conn.executemany("INSERT INTO proven_members VALUES (?, ?)", members.items())
    conn.execute("INSERT OR REPLACE INTO proven_reviews VALUES (?, ?, ?, ?)",
                 (int(ts), len(members), len(set(members) - before), len(before - set(members))))


def _save_reading(conn, ts: int, tally: Dict[str, list], rebuilt: bool = False) -> None:
    data = {c: [v[0], v[1], round(v[2]), round(v[3])] for c, v in tally.items()}
    conn.execute("INSERT OR REPLACE INTO proven_readings VALUES (?, ?, ?)",
                 (int(ts), int(rebuilt), json.dumps(data, separators=(",", ":"))))


def _prune(conn, now: float) -> None:
    """After DAYS only the first reading of each 4h is kept, for KEEP_S."""
    old = int(now - (DAYS + 1) * 86400)
    conn.execute("DELETE FROM proven_readings WHERE ts < ? AND ts NOT IN "
                 "(SELECT MIN(ts) FROM proven_readings WHERE ts < ? GROUP BY ts / ?)", (old, old, BAR_S))
    conn.execute("DELETE FROM proven_readings WHERE ts < ?", (int(now - KEEP_S),))


def _prepare(conn) -> None:
    for sql in _SCHEMA:
        conn.execute(sql)
    if conn.execute("SELECT 1 FROM proven_reviews LIMIT 1").fetchone():
        return
    seed = json.loads(SEED.read_text())
    _save_members(conn, {a: 0 for a in seed["members"]}, seed["reviewed"])
    for ts, tally in seed["readings"]:
        _save_reading(conn, ts, tally, rebuilt=True)


def _load() -> tuple:
    """(members, last review, last reading)"""
    import hl_persistence as hp
    with hp._reading() as conn:
        members = dict(conn.execute("SELECT address, misses FROM proven_members"))
        return (members, conn.execute("SELECT MAX(ts) FROM proven_reviews").fetchone()[0] or 0,
                conn.execute("SELECT MAX(ts) FROM proven_readings").fetchone()[0] or 0)


def build_body(now: float, every: Optional[Dict[str, str]] = None) -> Optional[dict]:
    """The view. ``every`` is filled with each coin's rows for coin_series."""
    import hl_persistence as hp
    with hp._reading() as conn:
        rows = conn.execute("SELECT ts, rebuilt, data FROM proven_readings WHERE ts >= ? ORDER BY ts",
                            (int(now - DAYS * 86400),)).fetchall()
        traders = conn.execute("SELECT COUNT(*) FROM proven_members").fetchone()[0]
        reviewed = conn.execute("SELECT MAX(ts) FROM proven_reviews").fetchone()[0]
    if not rows:
        return None
    shown, slot = [], None
    for ts, rebuilt, data in rows:
        if ts < now - HOURLY_S and ts // BAR_S == slot:
            continue
        slot = ts // BAR_S
        shown.append((ts, rebuilt, json.loads(data)))
    last = shown[-1][2]
    none = [0, 0, 0, 0]
    coins = [c for c, v in last.items() if c and v[0] + v[1] >= MIN_TRADERS]
    if every is not None:
        for c in {c for _, _, d in shown for c in d if c}:
            every[c] = json.dumps([[ts, *d.get(c, none)] for ts, _, d in shown], separators=(",", ":"))
    return {"as_of": shown[-1][0], "traders": traders, "reviewed": reviewed,
            "rebuilt_until": max((ts for ts, r, _ in shown if r), default=None),
            "market": [[ts, *d.get("", none)] for ts, _, d in shown],
            "coins": {c: [[ts, *d.get(c, none)] for ts, _, d in shown] for c in coins}}


# ---- Hyperliquid -----------------------------------------------------------------------

async def _post(session, kind: str, address: str, weight: Optional[int] = None, **more) -> Optional[object]:
    """One info request, tried twice. None when it failed."""
    for attempt in range(2):
        await hl_calls.acquire("cohorts", kind, weight)
        try:
            async with session.post(URL, json={"type": kind, "user": address, **more}) as resp:
                if resp.status == 200:
                    return await resp.json()
                if resp.status == 429:
                    hl_calls.rate_limited("cohorts")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            logger.debug("Proven traders: %s %s failed: %s", kind, address[:10], exc)
        await asyncio.sleep(hl_calls.backoff_delay(attempt))
    return None


def positions_of(state: dict) -> List[tuple]:
    """clearinghouseState -> (coin, signed size, price)"""
    from hl_intelligence import _normalize_coin
    out = []
    for p in state.get("assetPositions") or []:
        p = p["position"]
        size = float(p["szi"])
        if size:
            out.append((_normalize_coin(p["coin"]), size, abs(float(p["positionValue"]) / size)))
    return out


class Service:
    def __init__(self, post=_post, clock=time.time):
        self.post, self.clock = post, clock
        self.members: Dict[str, int] = {}
        self.reviewed = self.last = 0
        self.held: Dict[str, Dict[str, float]] = {}
        self.held_at: Dict[str, float] = {}
        self.review_try = self.pruned = 0.0

    def due(self, now: float) -> bool:
        """Once per hour slot; the slot starts MINUTE minutes past the hour."""
        slot = lambda t: (t - MINUTE * 60) // EVERY_S
        return slot(now) > slot(self.last)

    async def _holdings(self, session, address: str, coins: set, now: float) -> bool:
        """What the wallet holds of the coins it is short. False when that is not known."""
        if now - self.held_at.get(address, 0) < HOLDINGS_S:
            return True
        spot = await self.post(session, "spotClearinghouseState", address)
        stake = await self.post(session, "delegatorSummary", address) if "HYPE" in coins and spot is not None else {}
        if spot is None or stake is None:
            return address in self.held
        self.held[address], self.held_at[address] = hl_hedges.parse(spot, stake), now
        return True

    async def read(self, session) -> bool:
        """One reading of every member, stored if nearly all answered."""
        now, books = self.clock(), []
        for a in list(self.members):
            state = await self.post(session, "clearinghouseState", a)
            if state is None:
                continue
            pos = positions_of(state)
            short = {c for c, size, price in pos if size < 0 and -size * price >= rules.MIN_POSITION}
            if short and not await self._holdings(session, a, short, now):
                continue
            books.append(rules.book(pos, self.held.get(a)))
        if not self.members or len(books) < READY_SHARE * len(self.members):
            logger.warning("Proven traders: reading dropped, %d of %d wallets answered", len(books), len(self.members))
            return False
        tally, prune = rules.tally(books), now - self.pruned > 86400
        await self._write(lambda conn: (_save_reading(conn, now, tally), prune and _prune(conn, now)))
        self.last = int(now)
        if prune:
            self.pruned = now
        return True

    async def review(self, session) -> bool:
        """The monthly review. Needs the day's leaderboard; put off when too many wallets do not answer."""
        now, cands = self.clock(), {c.address: c for c in _candidates}
        if not cands:
            return False
        unread = set()
        for a, c in cands.items():
            state = await self.post(session, "clearinghouseState", a)
            if state is None:
                unread.add(a)
                continue
            usd = [abs(size) * price for _, size, price in positions_of(state)]
            c.n_positions, c.largest_position = len(usd), max(usd, default=0.0)
            c.perp_equity = float((state.get("marginSummary") or {}).get("accountValue") or 0)
        if len(unread) > (1 - READY_SHARE) * len(cands):
            return False
        # How often they trade takes a dearer request: members, and as many newcomers as could be needed.
        good = sorted((c for c in cands.values() if rules.passes(c)), key=lambda c: -c.all_time_pnl)
        new = [c for c in good if c.address not in self.members][:rules.SIZE]
        for c in [c for c in good if c.address in self.members] + new:
            fills = await self.post(session, "userFillsByTime", c.address, 120, aggregateByTime=True,
                                    startTime=int((now - rules.NONSTOP_BACK_S) * 1000))
            if fills is None:
                unread.add(c.address)
            else:
                c.nonstop = rules.nonstop([f["time"] for f in fills])
        ok = [c for c in good if c.address not in unread and (c.address in self.members or c in new)]
        before, after = self.members, rules.review(self.members, ok, unread=unread)
        await self._write(lambda conn: _save_members(conn, after, now, before))
        self.members, self.reviewed = after, int(now)
        logger.info("Proven traders: reviewed, %d traders, %d joined, %d left", len(after),
                    len(set(after) - set(before)), len(set(before) - set(after)))
        return True

    async def _write(self, write) -> None:
        import hl_persistence as hp
        failed = []
        await asyncio.wrap_future(hp.write_later(write, failed=lambda: failed.append(1)))
        if failed:
            raise RuntimeError("could not be stored")

    async def start(self) -> None:
        await self._write(_prepare)
        self.members, self.reviewed, self.last = await asyncio.to_thread(_load)
        await self.publish()

    async def publish(self) -> None:
        global _body, _coins
        every: Dict[str, str] = {}
        _body = await asyncio.to_thread(build_body, self.clock(), every)
        _coins = every

    async def tick(self, session) -> None:
        now = self.clock()
        if now - self.reviewed >= rules.REVIEW_EVERY_S and now - self.review_try >= REVIEW_RETRY_S and _candidates:
            self.review_try = now
            await self.review(session)
        if self.due(now) and await self.read(session):
            await self.publish()


async def run_forever() -> None:
    svc, ready = Service(), False
    await asyncio.sleep(120)                     # the start-up reads come first
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        while True:
            try:
                if not ready:
                    await svc.start()
                    ready = True
                await svc.tick(session)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Proven traders: %s: %s", type(exc).__name__, exc)
            await asyncio.sleep(RETRY_S if svc.due(time.time()) else 60)
