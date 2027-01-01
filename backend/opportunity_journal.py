"""Versioned decision snapshots and deduplicated opportunity transitions."""
from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import sqlite3
import threading
import time
from pathlib import Path

from opportunities import meaningful_transition

logger = logging.getLogger(__name__)

PRUNE_CHUNK = 20                 # rows per transaction: a write from the scan waits for one chunk at most
PRUNE_PAUSE_S = 0.15             # between transactions, longer than SQLite's retry interval, so the scan gets its turn


def prune(path, cutoff: float) -> int:
    """Delete snapshots and transitions older than ``cutoff``; returns the rows deleted. Runs in a thread on a
    connection of its own. Old snapshots are found in the primary key's index (about 10 MB), not in the table:
    with its payloads the table is over 2 GB, and a DELETE by candle read all of it."""
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA synchronous=NORMAL")
        old = [r[0] for r in conn.execute(
            "SELECT rowid FROM snapshots INDEXED BY sqlite_autoindex_snapshots_1 WHERE candle < ?", (cutoff,))]
        gone = 0

        def delete(table, ids):
            nonlocal gone
            marks = ",".join("?" * len(ids))
            # Read the rows before taking the write lock: the disk is slow, and the scan waits for the lock.
            for _ in conn.execute(f"SELECT payload FROM {table} WHERE rowid IN ({marks})", ids):
                pass
            with conn:
                conn.execute(f"DELETE FROM {table} WHERE rowid IN ({marks})", ids)
            gone += len(ids)
            time.sleep(PRUNE_PAUSE_S)
        for k in range(0, len(old), PRUNE_CHUNK):
            delete("snapshots", old[k:k + PRUNE_CHUNK])
        while True:                    # transitions are appended in time order: stop at the first recent one
            ids = [i for i, at in conn.execute("SELECT id, observed_at FROM transitions ORDER BY id LIMIT ?",
                                               (PRUNE_CHUNK,)) if at < cutoff]
            if not ids:
                return gone
            delete("transitions", ids)
    finally:
        conn.close()


class OpportunityJournal:
    def __init__(self, path=None):
        root = Path(os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") or Path(__file__).parent / "data")
        path = Path(path or os.environ.get("OPPORTUNITY_DB_PATH", str(root / "opportunities.db")))
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.pruning = None           # the thread deleting old rows, once started
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.retention_days = max(0, int(os.environ.get("OPPORTUNITY_RETENTION_DAYS", "90")))
        self.last_prune = 0
        # In-memory mirrors so an unchanged row costs no JSON encoding or write: the
        # synthesis pass records every row every minute, and most do not change.
        self._state_payload = {}      # (symbol, tf) -> last stored state payload
        self._snapshot_seen = set()   # (symbol, tf, candle, version) already inserted
        self._pending = []            # ((symbol, tf), snapshot key, [(sql, args)]) kept for write_later()
        self._writer = None
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS snapshots (
            symbol TEXT, timeframe TEXT, candle REAL, version TEXT, payload TEXT,
            PRIMARY KEY(symbol, timeframe, candle, version));
          CREATE TABLE IF NOT EXISTS states (symbol TEXT, timeframe TEXT, payload TEXT, PRIMARY KEY(symbol,timeframe));
          CREATE TABLE IF NOT EXISTS transitions (id INTEGER PRIMARY KEY, observed_at REAL, symbol TEXT,
            timeframe TEXT, opportunity_id TEXT, status TEXT, payload TEXT);
        """)

    def previous(self, symbol, timeframe):
        row = self.db.execute("SELECT payload FROM states WHERE symbol=? AND timeframe=?", (symbol, timeframe)).fetchone()
        return json.loads(row[0]) if row else None

    def record(self, row, opportunity, *, as_of, later=False):
        """later: keep the rows for write_later() instead of writing them now."""
        symbol, tf = row["symbol"], row["timeframe"]
        key = (symbol, tf)
        stored = self._state_payload.get(key)
        previous = json.loads(stored) if stored is not None else self.previous(symbol, tf)
        changed = meaningful_transition(previous, opportunity)
        encode = lambda obj: json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)
        payload = encode(opportunity)
        snap = (symbol, tf, row.get("signal_bar_close_time"), row.get("decision_version"))
        new_snapshot = snap not in self._snapshot_seen
        if not new_snapshot and payload == stored and not changed:
            return False   # nothing new since the last pass: same candle, same state
        writes = []
        # First observation of each candle is immutable: replay never sees later corrections/context.
        if new_snapshot:
            writes.append(("INSERT OR IGNORE INTO snapshots VALUES (?,?,?,?,?)", (*snap, encode(row))))
        if payload != stored:
            writes.append(("INSERT OR REPLACE INTO states VALUES (?,?,?)", (symbol, tf, payload)))
        if changed:
            writes.append(("INSERT INTO transitions(observed_at,symbol,timeframe,opportunity_id,status,payload) VALUES (?,?,?,?,?,?)",
                           (as_of, symbol, tf, opportunity["id"], opportunity["status"], payload)))
        if later:
            self._pending.append((key, snap, writes))
        else:
            with self.db:
                for sql, args in writes:
                    self.db.execute(sql, args)
        self._snapshot_seen.add(snap)
        self._state_payload[key] = payload
        if self.retention_days and as_of - self.last_prune >= 86400:
            cutoff = as_of - self.retention_days * 86400
            self.last_prune = as_of
            self.pruning = threading.Thread(target=self._prune, args=(cutoff,), name="journal-prune", daemon=True)
            self.pruning.start()
            # Rows carry their latest candle, so a week of candles is enough to skip re-encoding;
            # keeping all 90 days grew this set by ~1,500 tuples a day of uptime.
            recent = max(cutoff, as_of - 7 * 86400)
            self._snapshot_seen = {k for k in self._snapshot_seen if (k[2] or 0) >= recent}
        return changed

    def write_later(self):
        """Write the kept rows in one transaction, in the journal's own thread and connection: at a 4h
        close every market has a new row, and one commit each on the event loop stopped it for seconds.
        Returns the future, or None with nothing to write. Rows that could not be written are forgotten,
        so the next pass records them again."""
        batch, self._pending = self._pending, []
        if not batch:
            return None
        if self._writer is None:
            self._writer = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="journal")
        return self._writer.submit(self._write, batch)

    def _write(self, batch):
        try:
            conn = sqlite3.connect(self.path, timeout=30)
            try:
                with conn:
                    for _, _, writes in batch:
                        for sql, args in writes:
                            conn.execute(sql, args)
            finally:
                conn.close()
        except Exception:
            logger.exception("Opportunity journal: %d rows not written", len(batch))
            for key, snap, _ in batch:
                self._snapshot_seen.discard(snap)
                self._state_payload.pop(key, None)

    def _prune(self, cutoff):
        try:
            started = time.time()
            logger.info("Opportunity journal: %d old rows deleted in %.0fs", prune(self.path, cutoff), time.time() - started)
        except Exception:
            logger.warning("Opportunity journal: old rows not deleted", exc_info=True)

    def recent(self, limit=100):
        return [dict(r) for r in self.db.execute("SELECT * FROM transitions ORDER BY id DESC LIMIT ?", (min(500, max(1, limit)),))]

    def close(self):
        if self._writer is not None:
            self._writer.shutdown(wait=True)
        self.db.close()
