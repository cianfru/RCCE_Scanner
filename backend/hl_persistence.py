"""
hl_persistence.py
~~~~~~~~~~~~~~~~~
SQLite persistence layer for HyperLens wallet data.

Persists snapshots, trade log, and position-first-seen across restarts.
Data survives Railway redeploys when using a persistent volume.

Tables:
  snapshots          — position history per wallet (positions stored as JSON)
  trade_log          — reconstructed trade events
  position_first_seen — when each position was first detected

On Railway, mount a persistent volume at /data and set
  HYPERLENS_DB_PATH=/data/hyperlens.db
For local dev, defaults to ./hyperlens.db in the backend directory.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

_DB_PATH = os.environ.get("HYPERLENS_DB_PATH", str(Path(__file__).parent / "hyperlens.db"))

# Retention: how many days of snapshots to keep in DB
# In-memory deque stays at 300 (24h), but DB keeps 7 days for equity curves
_SNAPSHOT_RETENTION_DAYS = 30

# Max trade log entries per wallet in DB
_MAX_TRADES_PER_WALLET = 500

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    address TEXT NOT NULL,
    timestamp REAL NOT NULL,
    account_value REAL NOT NULL DEFAULT 0,
    positions_json TEXT NOT NULL,
    UNIQUE(address, timestamp)
);
CREATE INDEX IF NOT EXISTS idx_snap_addr_ts ON snapshots(address, timestamp DESC);

CREATE TABLE IF NOT EXISTS trade_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    address TEXT NOT NULL,
    coin TEXT NOT NULL,
    side TEXT NOT NULL,
    size_usd REAL,
    entry_px REAL,
    leverage REAL,
    pnl REAL,
    pnl_pct REAL,
    opened_at REAL,
    closed_at REAL,
    status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tl_addr ON trade_log(address);

-- How profitable traders leaned at each 4h candle close, per coin and per
-- sector / ecosystem / pocket. Kept for a year: it is the forward record for
-- testing whether their positioning predicts returns.
CREATE TABLE IF NOT EXISTS trader_lean (
    bar_close INTEGER NOT NULL,
    grp TEXT NOT NULL,
    long INTEGER NOT NULL,
    short INTEGER NOT NULL,
    long_usd REAL NOT NULL,
    short_usd REAL NOT NULL,
    PRIMARY KEY (bar_close, grp)
);

-- Profitable traders as a whole at the same closes: how many were counted (fresh readings that pass the
-- consensus filters), how many of them held any position, and how many were net long or net short over all
-- their coins. trader_lean counts positions (a trader in five coins counts five times); this counts traders.
CREATE TABLE IF NOT EXISTS band_stretch_record (
    day   INTEGER NOT NULL,
    pair  TEXT    NOT NULL,
    close REAL,
    mid   REAL,
    a     REAL,
    c     REAL,
    d_a   INTEGER,
    d_c   INTEGER,
    PRIMARY KEY (day, pair)
);

CREATE TABLE IF NOT EXISTS band_mark_events (
    pair  TEXT    NOT NULL,
    day   INTEGER NOT NULL,
    kind  TEXT    NOT NULL,
    PRIMARY KEY (pair, day, kind)
);

CREATE TABLE IF NOT EXISTS band_mark_coverage (
    pair  TEXT    PRIMARY KEY,
    day   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS trader_lean_traders (
    bar_close INTEGER PRIMARY KEY,
    counted INTEGER NOT NULL,
    positioned INTEGER NOT NULL,
    long INTEGER NOT NULL,
    short INTEGER NOT NULL,
    roster_version INTEGER
);

-- Position change log: one row per coin whose size changed between two readings of a tracked
-- wallet (beyond dust, hl_cadence.changed). t0/t1: the previous and this reading, so the change
-- happened in between. Read by hl_entities (lockstep wallets); kept _CHANGES_RETENTION_DAYS.
CREATE TABLE IF NOT EXISTS position_changes (
    address TEXT NOT NULL,
    t0 REAL NOT NULL,
    t1 REAL NOT NULL,
    coin TEXT NOT NULL,
    size_before REAL NOT NULL,
    size_after REAL NOT NULL,
    px REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pc_t1 ON position_changes(t1);

-- When the profitable-trader list was rebuilt and how many wallets joined and left it. A step
-- in a coin's stored counts at a rebuild is the list changing, not trading. roster_members is
-- the last list (to count the next change). joined/left NULL: not known.
CREATE TABLE IF NOT EXISTS roster_rebuilds (
    ts INTEGER PRIMARY KEY,
    profitable INTEGER,
    joined INTEGER,
    left INTEGER,
    note TEXT
);
CREATE TABLE IF NOT EXISTS roster_members (address TEXT PRIMARY KEY);

-- Spot (and staked HYPE) holdings of tracked wallets holding shorts (hl_hedges): a short covered
-- by them is a funding trade and is counted by net exposure. coin '' marks a wallet read with
-- nothing held. Replaced as a whole on each save (a few hundred rows).
CREATE TABLE IF NOT EXISTS wallet_hedges (
    address TEXT NOT NULL,
    coin TEXT NOT NULL,
    amount REAL NOT NULL,
    ts REAL NOT NULL,
    PRIMARY KEY (address, coin)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS position_first_seen (
    address TEXT NOT NULL,
    coin TEXT NOT NULL,
    first_seen_at REAL NOT NULL,
    PRIMARY KEY (address, coin)
);
"""


# ---------------------------------------------------------------------------
# DB connection
# ---------------------------------------------------------------------------

_conn: Optional[sqlite3.Connection] = None
_opening = threading.Lock()


def _get_conn() -> sqlite3.Connection:
    if _conn is None:
        with _opening:                       # background reads may ask for it at the same moment
            _open()
    return _conn


def _open() -> None:
    global _conn
    if _conn is None:
        db_dir = os.path.dirname(_DB_PATH)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)

        conn = sqlite3.connect(_DB_PATH, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")      # Better concurrent reads
        conn.execute("PRAGMA synchronous=NORMAL")     # Faster writes, still safe
        conn.execute("PRAGMA busy_timeout=5000")      # Wait up to 5s on locks
        conn.executescript(_SCHEMA)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(trader_lean)")}
        if "roster_version" not in cols:      # rows from before roster version 2 keep NULL
            conn.execute("ALTER TABLE trader_lean ADD COLUMN roster_version INTEGER")
        # One coin's record (the coin page) without walking every group of every close.
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tl_grp ON trader_lean(grp, bar_close)")
        conn.commit()
        _conn = conn                         # only once its tables are ready
        logger.info("HyperLens DB: opened at %s", _DB_PATH)


@contextlib.contextmanager
def _reading():
    """A connection of its own for a long read in a background thread. SQLite lets one thread at a time use
    a connection, so a long read on the shared one stopped the event loop at its next small query."""
    _get_conn()                                # the file and its tables exist
    conn = sqlite3.connect(_DB_PATH, check_same_thread=False)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA query_only=1")
        yield conn
    finally:
        conn.close()


_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hyperlens-write")


def write_later(write: Callable[[sqlite3.Connection], object], failed: Optional[Callable[[], None]] = None) -> Future:
    """Run write(connection) as one transaction in the writer thread, in the order asked, on a connection of its
    own. For rows saved while the app runs: each one lands on index pages the disk takes milliseconds to read,
    and on the event loop every request waited for them. failed() is called when the write did not happen."""
    _get_conn()                                # the file and its tables exist
    return _writer.submit(_write, _DB_PATH, write, failed)


def _write(path: str, write, failed) -> None:
    try:
        conn = sqlite3.connect(path)
        try:
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=30000")
            write(conn)
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("HyperLens DB: background write failed: %s", exc)
        if failed is not None:
            failed()


# ---------------------------------------------------------------------------
# Save operations (called after each poll)
# ---------------------------------------------------------------------------

_INSERT_SNAPSHOT = ("INSERT OR IGNORE INTO snapshots (address, timestamp, account_value, positions_json) "
                    "VALUES (?, ?, ?, ?)")
_SAVE_CHUNK = 10                 # rows per transaction in the background save: other writers wait for one chunk at most


def _snapshot_rows(snapshots_dict: Dict[str, deque]) -> List[tuple]:
    """The latest reading of each wallet as a table row."""
    return [(address, snaps[-1].timestamp, snaps[-1].account_value, json.dumps([asdict(p) for p in snaps[-1].positions]))
            for address, snaps in snapshots_dict.items() if snaps]


def save_snapshots(snapshots_dict: Dict[str, deque]) -> int:
    """Persist the latest snapshot of each wallet, waiting for the disk. Returns the number saved."""
    rows = _snapshot_rows(snapshots_dict)
    if not rows:
        return 0
    try:
        conn = _get_conn()
        conn.executemany(_INSERT_SNAPSHOT, rows)
        conn.commit()
        return len(rows)
    except Exception as exc:
        logger.warning("HyperLens DB: snapshot save error: %s", exc)
        return 0


_save_thread: Optional[threading.Thread] = None


def save_snapshots_in_background(snapshots_dict: Dict[str, deque]) -> Optional[threading.Thread]:
    """save_snapshots without stopping the event loop: each row lands on index pages all over the file, so on a
    cold disk the save can take a minute. The rows are taken now and written by a thread on a connection of its
    own. None while an earlier save is still running."""
    global _save_thread
    if _save_thread is not None and _save_thread.is_alive():
        return None
    _get_conn()
    _save_thread = threading.Thread(target=_write_snapshots, args=(_DB_PATH, _snapshot_rows(snapshots_dict)),
                                    name="snapshot-save", daemon=True)
    _save_thread.start()
    return _save_thread


def _write_snapshots(path: str, rows: List[tuple]) -> None:
    try:
        conn = sqlite3.connect(path)
        try:
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=30000")
            for k in range(0, len(rows), _SAVE_CHUNK):
                conn.executemany(_INSERT_SNAPSHOT, rows[k:k + _SAVE_CHUNK])
                conn.commit()
                time.sleep(0.005)          # lets a waiting writer in
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("HyperLens DB: snapshot save error: %s", exc)


def save_trade_events(trade_log: Dict[str, List[dict]], since_timestamp: float = 0) -> int:
    """Persist new trade events to DB.

    Args:
        trade_log: address -> list of trade dicts
        since_timestamp: only save trades with closed_at or opened_at > this timestamp

    Returns number of trades saved.
    """
    conn = _get_conn()
    count = 0

    rows = []
    for address, trades in trade_log.items():
        for t in trades:
            # Only save recent events (avoid re-inserting old ones)
            event_time = t.get("closed_at") or t.get("opened_at") or 0
            if event_time and event_time > since_timestamp:
                rows.append((
                    address,
                    t["coin"],
                    t["side"],
                    t.get("size_usd", 0),
                    t.get("entry_px", 0),
                    t.get("leverage", 0),
                    t.get("pnl", 0),
                    t.get("pnl_pct", 0),
                    t.get("opened_at"),
                    t.get("closed_at"),
                    t["status"],
                ))

    if rows:
        try:
            conn.executemany(
                "INSERT INTO trade_log "
                "(address, coin, side, size_usd, entry_px, leverage, pnl, pnl_pct, opened_at, closed_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()
            count = len(rows)
        except Exception as exc:
            logger.warning("HyperLens DB: trade save error: %s", exc)

    return count


def save_position_first_seen(first_seen: Dict[str, Dict[str, float]]) -> int:
    """Persist position first-seen timestamps (upsert)."""
    conn = _get_conn()
    count = 0

    rows = []
    for address, coins in first_seen.items():
        for coin, ts in coins.items():
            rows.append((address, coin, ts))

    if rows:
        try:
            conn.executemany(
                "INSERT OR REPLACE INTO position_first_seen (address, coin, first_seen_at) "
                "VALUES (?, ?, ?)",
                rows,
            )
            conn.commit()
            count = len(rows)
        except Exception as exc:
            logger.warning("HyperLens DB: first_seen save error: %s", exc)

    return count


# ---------------------------------------------------------------------------
# Load operations (called on startup)
# ---------------------------------------------------------------------------

def load_snapshots(max_age_hours: int = 24) -> Dict[str, list]:
    """Load recent snapshots from DB.

    Args:
        max_age_hours: only load snapshots from the last N hours

    Returns: {address: [list of (timestamp, account_value, positions_list)]}
    """
    cutoff = time.time() - (max_age_hours * 3600)

    result: Dict[str, list] = {}
    try:
        with _reading() as conn:
            cursor = conn.execute(
                "SELECT address, timestamp, account_value, positions_json "
                "FROM snapshots WHERE timestamp > ? ORDER BY timestamp ASC",
                (cutoff,),
            )
            for address, ts, av, pos_json in cursor:
                try:
                    positions = json.loads(pos_json)
                except (json.JSONDecodeError, TypeError):
                    positions = []

                if address not in result:
                    result[address] = []
                result[address].append({
                    "timestamp": ts,
                    "account_value": av,
                    "positions": positions,
                })
    except Exception as exc:
        logger.warning("HyperLens DB: snapshot load error: %s", exc)

    logger.info("HyperLens DB: loaded snapshots for %d wallets (cutoff=%dh)", len(result), max_age_hours)
    return result


def load_trade_log() -> Dict[str, List[dict]]:
    """Load all trade events from DB.

    Returns: {address: [list of trade dicts]}
    """
    conn = _get_conn()
    result: Dict[str, List[dict]] = {}

    try:
        cursor = conn.execute(
            "SELECT address, coin, side, size_usd, entry_px, leverage, "
            "pnl, pnl_pct, opened_at, closed_at, status "
            "FROM trade_log ORDER BY id ASC"
        )
        for row in cursor:
            address = row[0]
            trade = {
                "coin": row[1],
                "side": row[2],
                "size_usd": row[3],
                "entry_px": row[4],
                "leverage": row[5],
                "pnl": row[6],
                "pnl_pct": row[7],
                "opened_at": row[8],
                "closed_at": row[9],
                "status": row[10],
            }
            if address not in result:
                result[address] = []
            result[address].append(trade)
    except Exception as exc:
        logger.warning("HyperLens DB: trade log load error: %s", exc)

    total = sum(len(v) for v in result.values())
    logger.info("HyperLens DB: loaded %d trades for %d wallets", total, len(result))
    return result


def load_position_first_seen() -> Dict[str, Dict[str, float]]:
    """Load position first-seen timestamps from DB.

    Returns: {address: {coin: timestamp}}
    """
    conn = _get_conn()
    result: Dict[str, Dict[str, float]] = {}

    try:
        cursor = conn.execute(
            "SELECT address, coin, first_seen_at FROM position_first_seen"
        )
        for address, coin, ts in cursor:
            if address not in result:
                result[address] = {}
            result[address][coin] = ts
    except Exception as exc:
        logger.warning("HyperLens DB: first_seen load error: %s", exc)

    total = sum(len(v) for v in result.values())
    logger.info("HyperLens DB: loaded %d position first-seen entries", total)
    return result


# ---------------------------------------------------------------------------
# Cleanup (called periodically)
# ---------------------------------------------------------------------------

_LEAN_RETENTION_DAYS = 400


def save_trader_lean(bar_close: int, rows: Dict[str, dict], roster_version: Optional[int] = None) -> int:
    """Store one candle close's profitable-trader lean (idempotent per bar). ``roster_version``
    marks which roster rules produced it (NULL on rows written before version 2), so studies
    can split the series where the cohort changed."""
    conn = _get_conn()
    conn.executemany(
        "INSERT OR REPLACE INTO trader_lean (bar_close, grp, long, short, long_usd, short_usd, roster_version) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(int(bar_close), g, r["long"], r["short"], r["long_usd"], r["short_usd"], roster_version)
         for g, r in rows.items()],
    )
    conn.execute("DELETE FROM trader_lean WHERE bar_close < ?", (time.time() - _LEAN_RETENTION_DAYS * 86400,))
    conn.commit()
    return len(rows)


def save_trader_counts(bar_close: int, counts: dict, roster_version: Optional[int] = None) -> None:
    """Store one close's profitable traders as a whole (idempotent per bar): counted, positioned, long, short."""
    conn = _get_conn()
    conn.execute(
        "INSERT OR REPLACE INTO trader_lean_traders (bar_close, counted, positioned, long, short, roster_version) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (int(bar_close), counts["counted"], counts["positioned"], counts["long"], counts["short"], roster_version),
    )
    conn.execute("DELETE FROM trader_lean_traders WHERE bar_close < ?", (time.time() - _LEAN_RETENTION_DAYS * 86400,))
    conn.commit()


def save_band_stretch(day: int, per_pair: Dict[str, dict]) -> int:
    """The daily band-stretch readings of the market history's coins (band_stretch.py), one row per coin per day,
    kept for a fair test of the readings on tops after the stretch-at-tops study. Idempotent per day and coin."""
    rows = [(int(day), pair, v.get("close"), v.get("mid"), v.get("a"), v.get("c"),
             None if v.get("d_a") is None else int(v["d_a"]), None if v.get("d_c") is None else int(v["d_c"]))
            for pair, v in per_pair.items()]
    if not rows:
        return 0
    conn = _get_conn()
    conn.executemany("INSERT OR REPLACE INTO band_stretch_record (day, pair, close, mid, a, c, d_a, d_c) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    return len(rows)


def load_band_stretch(day: int) -> List[tuple]:
    """(pair, close, mid, a, c, d_a, d_c) recorded for one day."""
    return _get_conn().execute("SELECT pair, close, mid, a, c, d_a, d_c FROM band_stretch_record WHERE day = ? "
                               "ORDER BY pair", (int(day),)).fetchall()


def save_band_marks(day: int, per_pair: Dict[str, Dict[str, List[int]]]) -> int:
    """The band model's marks of the market history's coins (band_marks_live.py), computed on the run for `day`:
    each coin's mark days by kind, and the day its marks were last computed. Idempotent. Returns the marks added."""
    conn = _get_conn()
    before = conn.total_changes
    conn.executemany("INSERT OR IGNORE INTO band_mark_events (pair, day, kind) VALUES (?, ?, ?)",
                     [(pair, int(d), kind) for pair, kinds in per_pair.items() for kind, ds in kinds.items() for d in ds])
    added = conn.total_changes - before
    conn.executemany("INSERT OR REPLACE INTO band_mark_coverage (pair, day) VALUES (?, ?)",
                     [(pair, int(day)) for pair in per_pair])
    conn.commit()
    return added


def load_band_marks(since_day: int) -> Tuple[List[tuple], Dict[str, int]]:
    """(pair, day, kind) of the marks from since_day on, and each coin's last computed day."""
    conn = _get_conn()
    events = conn.execute("SELECT pair, day, kind FROM band_mark_events WHERE day >= ? ORDER BY pair, day",
                          (int(since_day),)).fetchall()
    coverage = dict(conn.execute("SELECT pair, day FROM band_mark_coverage").fetchall())
    return events, coverage


def last_band_marks_day() -> Optional[int]:
    """The latest day the marks were computed for, or None before the first run."""
    row = _get_conn().execute("SELECT MAX(day) FROM band_mark_coverage").fetchone()
    return None if not row or row[0] is None else int(row[0])


def load_trader_counts(lo: int, hi: int) -> List[tuple]:
    """(bar_close, counted, positioned, long, short) for lo <= bar_close <= hi, oldest first."""
    return _get_conn().execute(
        "SELECT bar_close, counted, positioned, long, short FROM trader_lean_traders WHERE bar_close BETWEEN ? AND ? "
        "ORDER BY bar_close", (int(lo), int(hi))).fetchall()


def last_trader_lean_bar() -> int:
    """The newest recorded close (0 when none)."""
    return int(_get_conn().execute("SELECT MAX(bar_close) FROM trader_lean").fetchone()[0] or 0)


def load_trader_lean(prefix: str, since: float, min_version: Optional[int] = None) -> List[tuple]:
    """(bar_close, grp, long, short, long_usd, short_usd) rows for groups starting with prefix;
    with min_version, only rows counted that way or later (comparisons with today's counts)."""
    q = ("SELECT bar_close, grp, long, short, long_usd, short_usd FROM trader_lean "
         # "+grp": keep this on the (bar_close, grp) key; idx_tl_grp would walk every stored close.
         "WHERE +grp >= ? AND +grp < ? AND bar_close >= ?")
    args = [prefix, prefix + "\uffff", int(since)]
    if min_version is not None:
        q, args = q + " AND roster_version >= ?", args + [int(min_version)]
    return _get_conn().execute(q + " ORDER BY bar_close", args).fetchall()


def save_roster_rebuild(ts: float, profitable: List[str]) -> Tuple[Optional[int], Optional[int]]:
    """Record a rebuild of the profitable-trader list; returns (joined, left), None when the
    previous list is not known. The first time, past rebuilds are estimated from the snapshots."""
    conn = _get_conn()
    if not conn.execute("SELECT 1 FROM roster_rebuilds LIMIT 1").fetchone():
        _estimate_past_rebuilds(conn)
    prev = {r[0] for r in conn.execute("SELECT address FROM roster_members")}
    now = set(profitable)
    joined, left = (len(now - prev), len(prev - now)) if prev else (None, None)
    conn.execute("INSERT OR REPLACE INTO roster_rebuilds (ts, profitable, joined, left) VALUES (?, ?, ?, ?)",
                 (int(ts), len(now), joined, left))
    conn.execute("DELETE FROM roster_members")
    conn.executemany("INSERT INTO roster_members (address) VALUES (?)", [(a,) for a in sorted(now)])
    conn.execute("DELETE FROM roster_rebuilds WHERE ts < ?", (time.time() - _LEAN_RETENTION_DAYS * 86400,))
    conn.commit()
    return joined, left


# Snapshots are cut at 30 days, so every wallet's oldest remaining one falls just after the cut:
# a wallet with no position is read every 2 h and saved hourly, so its oldest one can be up to
# about 3 h later than the oldest of all. Those hours are retention, not a rebuild.
_ESTIMATE_SKIP_S = 4 * 3600


def _estimate_past_rebuilds(conn: sqlite3.Connection, min_joined: int = 5) -> int:
    """Rebuilds before they were recorded: hours in which several tracked wallets had their first
    stored snapshot (hourly saves, kept 30 days), so up to an hour after the rebuild. Both lists
    count here, and wallets that left are not known. Also marks the switch to roster version 2
    (new rules) when the 4h record has rows from before it."""
    first = conn.execute("SELECT MIN(timestamp) FROM snapshots").fetchone()[0]
    rows: List[tuple] = []
    if first is not None:
        hours: Dict[int, int] = {}
        for (ts,) in conn.execute("SELECT MIN(timestamp) FROM snapshots GROUP BY address"):
            h = int(ts // 3600) * 3600
            hours[h] = hours.get(h, 0) + 1
        rows = [(h, None, n, None, None) for h, n in sorted(hours.items())
                if h >= first + _ESTIMATE_SKIP_S and n >= min_joined]
    v2 = conn.execute("SELECT MIN(bar_close) FROM trader_lean WHERE roster_version IS NOT NULL").fetchone()[0]
    if v2 is not None and conn.execute(
            "SELECT 1 FROM trader_lean WHERE roster_version IS NULL AND bar_close < ? LIMIT 1", (v2,)).fetchone():
        rows.append((int(v2), None, None, None, "rules"))
    conn.executemany("INSERT OR IGNORE INTO roster_rebuilds (ts, profitable, joined, left, note) VALUES (?, ?, ?, ?, ?)", rows)
    return len(rows)


def save_hedges(held: Dict[str, tuple], empty: Dict[str, float]) -> int:
    """held: address -> (read at, {coin: amount}); empty: address -> read at (nothing held)."""
    rows = [(a, c, float(v), float(ts)) for a, (ts, coins) in held.items() for c, v in coins.items()]
    rows += [(a, "", 0.0, float(ts)) for a, ts in empty.items()]
    conn = _get_conn()
    conn.execute("DELETE FROM wallet_hedges")
    conn.executemany("INSERT OR REPLACE INTO wallet_hedges (address, coin, amount, ts) VALUES (?, ?, ?, ?)", rows)
    conn.commit()
    return len(rows)


def load_hedges(since: float) -> List[tuple]:
    """(address, coin, amount, ts) read at or after since."""
    return _get_conn().execute(
        "SELECT address, coin, amount, ts FROM wallet_hedges WHERE ts >= ?", (float(since),)).fetchall()


def mark_counting_change(ts: float, note: str) -> bool:
    """Once: a dated marker that the way positions are counted changed (the coin chart's dot)."""
    conn = _get_conn()
    if conn.execute("SELECT 1 FROM roster_rebuilds WHERE note = ?", (note,)).fetchone():
        return False
    conn.execute("INSERT OR IGNORE INTO roster_rebuilds (ts, profitable, joined, left, note) VALUES (?, NULL, NULL, NULL, ?)",
                 (int(ts), note))
    conn.commit()
    return True


def load_roster_rebuilds(since: float) -> List[tuple]:
    """(ts, profitable, joined, left, note), oldest first. note "rules": the list's rules changed."""
    return _get_conn().execute(
        "SELECT ts, profitable, joined, left, note FROM roster_rebuilds WHERE ts >= ? ORDER BY ts",
        (int(since),)).fetchall()


_BARS_DAYS = 180
_bars_cache: List = [None, []]        # [(connection, newest close), every close of the last _BARS_DAYS]


def _recorded_bars(conn: sqlite3.Connection) -> List[int]:
    """The 4h closes that were recorded, read again only when a new close arrives."""
    newest = (id(conn), conn.execute("SELECT MAX(bar_close) FROM trader_lean").fetchone()[0])
    if newest != _bars_cache[0]:
        _bars_cache[:] = [newest, [r[0] for r in conn.execute(
            "SELECT DISTINCT bar_close FROM trader_lean WHERE bar_close >= ? ORDER BY bar_close",
            (int(time.time()) - _BARS_DAYS * 86400,))]]
    return _bars_cache[1]


def load_coin_lean(coin: str, since: float) -> Tuple[List[int], Dict[int, tuple]]:
    """One coin's profitable-trader record: every recorded 4h close, and the coin's
    (long, short, long_usd, short_usd) at the closes where any of them held it."""
    conn = _get_conn()
    bars = [b for b in _recorded_bars(conn) if b >= since]
    vals = {r[0]: tuple(r[1:]) for r in conn.execute(
        "SELECT bar_close, long, short, long_usd, short_usd FROM trader_lean WHERE grp = ? AND bar_close >= ?",
        (f"coin:{coin}", int(since)))}
    return bars, vals


_CHANGES_RETENTION_DAYS = 30


def save_position_changes(rows: List[tuple], conn: Optional[sqlite3.Connection] = None) -> int:
    """rows: (address, t0, t1, coin, size_before, size_after, px). conn: see write_later."""
    if not rows:
        return 0
    conn = conn or _get_conn()
    conn.executemany("INSERT INTO position_changes (address, t0, t1, coin, size_before, size_after, px) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    return len(rows)


def position_changes_first_ts() -> Optional[float]:
    """When the change log starts (None when empty)."""
    row = _get_conn().execute("SELECT MIN(t1) FROM position_changes").fetchone()
    return row[0] if row and row[0] is not None else None


def load_position_changes(since: float) -> Dict[str, List[tuple]]:
    """address -> [(t0, t1, coin, size_before, size_after, px)] logged since ``since``, oldest first."""
    out: Dict[str, List[tuple]] = {}
    with _reading() as conn:
        for a, t0, t1, coin, b, af, px in conn.execute(
                "SELECT address, t0, t1, coin, size_before, size_after, px FROM position_changes "
                "WHERE t1 >= ? ORDER BY t1", (since,)):
            out.setdefault(a, []).append((t0, t1, coin, b, af, px))
    return out


# Position details are only needed for the last few hours (startup restore reads 6h);
# account values stay for the 30-day equity curves. Older rows keep account_value
# and drop positions_json, which was nearly all of the file (2.2 GB by September 2026).
_POSITIONS_KEEP_HOURS = 24
_PRUNE_CHUNK = 5000
_VACUUM_MIN_FREE_MB = 100          # compact when the file exceeds twice the live data by this much


def prune_positions(now: Optional[float] = None) -> int:
    """Clear positions_json on snapshots older than _POSITIONS_KEEP_HOURS, in small
    transactions with a WAL checkpoint after each, so the log never grows large."""
    conn = _get_conn()
    cutoff = (time.time() if now is None else now) - _POSITIONS_KEEP_HOURS * 3600
    total, last_id = 0, 0
    while True:                            # walk ids once (rows are appended in time order)
        ids = [r[0] for r in conn.execute(
            "SELECT id FROM snapshots WHERE id > ? AND timestamp < ? ORDER BY id LIMIT ?",
            (last_id, cutoff, _PRUNE_CHUNK))]
        if not ids:
            return total
        last_id = ids[-1]
        cur = conn.execute(
            f"UPDATE snapshots SET positions_json = '[]' WHERE id IN ({','.join('?' * len(ids))}) "
            "AND positions_json != '[]'", ids)
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        total += cur.rowcount


def compact(force: bool = False) -> dict:
    """VACUUM when the file is much larger than its live data (shrunk rows leave pages half
    empty rather than free, so the free-page count alone misses it), and only if the disk
    has room for the copy."""
    import shutil
    conn = _get_conn()
    file_mb = os.path.getsize(_DB_PATH) / 1e6
    snap_bytes, snap_rows = conn.execute("SELECT COALESCE(SUM(LENGTH(positions_json)), 0), COUNT(*) FROM snapshots").fetchone()
    trade_rows = conn.execute("SELECT COUNT(*) FROM trade_log").fetchone()[0]
    live_mb = (snap_bytes + 120 * snap_rows + 200 * trade_rows) / 1e6
    out = {"file_mb": round(file_mb, 1), "live_mb": round(live_mb, 1), "vacuumed": False}
    if file_mb < 2 * live_mb + _VACUUM_MIN_FREE_MB and not force:
        return out
    disk_free_mb = shutil.disk_usage(os.path.dirname(os.path.abspath(_DB_PATH))).free / 1e6
    if disk_free_mb < 2 * live_mb + 200:      # VACUUM writes a copy of the live data (and its WAL)
        out["skipped"] = f"only {disk_free_mb:.0f} MB free on disk"
        return out
    before = os.path.getsize(_DB_PATH)
    conn.execute("VACUUM")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    out.update(vacuumed=True, before_mb=round(before / 1e6, 1), after_mb=round(os.path.getsize(_DB_PATH) / 1e6, 1))
    logger.info("HyperLens DB: compacted %.0f MB -> %.0f MB", out["before_mb"], out["after_mb"])
    return out


def cleanup_old_data() -> dict:
    """Remove data older than retention period.

    Returns summary of rows deleted.
    """
    conn = _get_conn()
    cutoff = time.time() - (_SNAPSHOT_RETENTION_DAYS * 24 * 3600)
    deleted = {"snapshots": 0, "trades": 0}

    try:
        # Delete old snapshots
        cursor = conn.execute("DELETE FROM snapshots WHERE timestamp < ?", (cutoff,))
        deleted["snapshots"] = cursor.rowcount

        # Trim trade log: keep only last N per wallet
        # First get wallets with too many trades
        wallets = conn.execute(
            "SELECT address, COUNT(*) as cnt FROM trade_log "
            "GROUP BY address HAVING cnt > ?",
            (_MAX_TRADES_PER_WALLET,),
        ).fetchall()

        for address, cnt in wallets:
            excess = cnt - _MAX_TRADES_PER_WALLET
            conn.execute(
                "DELETE FROM trade_log WHERE id IN ("
                "  SELECT id FROM trade_log WHERE address = ? ORDER BY id ASC LIMIT ?"
                ")",
                (address, excess),
            )
            deleted["trades"] += excess

        # Clean up first_seen for positions that no longer exist
        # (old entries where the position was closed long ago)
        cursor = conn.execute("DELETE FROM position_changes WHERE t1 < ?",
                              (time.time() - _CHANGES_RETENTION_DAYS * 86400,))
        deleted["position_changes"] = cursor.rowcount

        old_first_seen_cutoff = time.time() - (7 * 24 * 3600)  # 7 days
        cursor = conn.execute(
            "DELETE FROM position_first_seen WHERE first_seen_at < ?",
            (old_first_seen_cutoff,),
        )
        deleted["first_seen"] = cursor.rowcount

        conn.commit()

        deleted["positions_pruned"] = prune_positions()
        deleted["compact"] = compact()

        if any(v for k, v in deleted.items() if k != "compact") or deleted["compact"].get("vacuumed"):
            logger.info("HyperLens DB cleanup: %s", deleted)

    except Exception as exc:
        logger.warning("HyperLens DB: cleanup error: %s", exc)

    return deleted


def get_db_stats() -> dict:
    """Get DB statistics for status endpoint."""
    conn = _get_conn()
    try:
        snap_count = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
        snap_wallets = conn.execute("SELECT COUNT(DISTINCT address) FROM snapshots").fetchone()[0]
        trade_count = conn.execute("SELECT COUNT(*) FROM trade_log").fetchone()[0]
        trade_wallets = conn.execute("SELECT COUNT(DISTINCT address) FROM trade_log").fetchone()[0]
        fs_count = conn.execute("SELECT COUNT(*) FROM position_first_seen").fetchone()[0]
        change_count = conn.execute("SELECT COUNT(*) FROM position_changes").fetchone()[0]

        # Oldest/newest snapshot
        oldest = conn.execute("SELECT MIN(timestamp) FROM snapshots").fetchone()[0]
        newest = conn.execute("SELECT MAX(timestamp) FROM snapshots").fetchone()[0]

        # DB file size
        db_size_mb = os.path.getsize(_DB_PATH) / (1024 * 1024) if os.path.exists(_DB_PATH) else 0
        page = conn.execute("PRAGMA page_size").fetchone()[0]
        free_mb = conn.execute("PRAGMA freelist_count").fetchone()[0] * page / (1024 * 1024)

        return {
            "db_path": _DB_PATH,
            "db_size_mb": round(db_size_mb, 2),
            "db_free_mb": round(free_mb, 2),
            "snapshots": snap_count,
            "snapshot_wallets": snap_wallets,
            "trades": trade_count,
            "trade_wallets": trade_wallets,
            "position_first_seen": fs_count,
            "position_changes": change_count,
            "oldest_snapshot": oldest,
            "newest_snapshot": newest,
            "retention_days": _SNAPSHOT_RETENTION_DAYS,
        }
    except Exception as exc:
        return {"error": str(exc)}


# ---------------------------------------------------------------------------
# Extended equity history (longer than in-memory deque)
# ---------------------------------------------------------------------------

def max_account_values(since: float) -> Dict[str, float]:
    """address -> highest perp account value among the snapshots stored since ``since``.
    NOT INDEXED: the address index does not hold the value, so it costs one scattered disk read per row
    (about 120,000 for 30 days); reading the table in order takes about a tenth of that."""
    with _reading() as conn:
        return dict(conn.execute("SELECT address, MAX(account_value) FROM snapshots NOT INDEXED "
                                 "WHERE timestamp >= ? GROUP BY address", (since,)))


def load_equity_history(address: str, days: int = 7) -> List[dict]:
    """Load extended equity curve from DB for a wallet.

    Returns up to `days` worth of AV history — much longer than the
    300-snapshot in-memory deque (~24h).
    """
    conn = _get_conn()
    cutoff = time.time() - (days * 24 * 3600)

    result = []
    try:
        cursor = conn.execute(
            "SELECT timestamp, account_value FROM snapshots "
            "WHERE address = ? AND timestamp > ? ORDER BY timestamp ASC",
            (address, cutoff),
        )
        for ts, av in cursor:
            if av > 0:
                result.append({"timestamp": ts, "value": round(av, 2)})
    except Exception as exc:
        logger.warning("HyperLens DB: equity history load error: %s", exc)

    return result


def load_full_trade_history(address: str, limit: int = 200) -> List[dict]:
    """Load extended trade history from DB for a wallet.

    Returns more trades than the in-memory 200-entry limit.
    """
    conn = _get_conn()
    result = []

    try:
        cursor = conn.execute(
            "SELECT coin, side, size_usd, entry_px, leverage, pnl, pnl_pct, "
            "opened_at, closed_at, status "
            "FROM trade_log WHERE address = ? ORDER BY id DESC LIMIT ?",
            (address, limit),
        )
        for row in cursor:
            result.append({
                "coin": row[0],
                "side": row[1],
                "size_usd": row[2],
                "entry_px": row[3],
                "leverage": row[4],
                "pnl": row[5],
                "pnl_pct": row[6],
                "opened_at": row[7],
                "closed_at": row[8],
                "status": row[9],
            })
    except Exception as exc:
        logger.warning("HyperLens DB: trade history load error: %s", exc)

    return result
