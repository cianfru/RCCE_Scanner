"""Start-up database work that used to stop the server: the journal's clean-up (opportunity_journal.prune) and the
signal-age query (signal_log.get_signal_first_seen_map)."""
import asyncio
import logging
import sqlite3

import signal_log
from opportunity_journal import OpportunityJournal, prune

DAY = 86400
NOW = 1_800_000_000.0


def put(j, symbol, candle, at):
    j.db.execute("INSERT INTO snapshots VALUES (?,?,?,?,?)", (symbol, "4h", candle, "v", "{}"))
    j.db.execute("INSERT INTO transitions(observed_at,symbol,timeframe,opportunity_id,status,payload) "
                 "VALUES (?,?,?,?,?,?)", (at, symbol, "4h", "x", "y", "{}"))


def row(symbol):
    return {"symbol": symbol, "timeframe": "4h", "signal_bar_close_time": NOW, "decision_version": "v"}


def test_the_clean_up_deletes_old_rows_only_and_off_the_scans_connection(tmp_path):
    j = OpportunityJournal(path=tmp_path / "o.db")
    for i in range(50):
        put(j, f"OLD{i}", NOW - 91 * DAY, NOW - 91 * DAY + i)
    for i in range(5):
        put(j, f"NEW{i}", NOW - 89 * DAY, NOW - 89 * DAY + i)
    j.db.commit()
    seen = []
    j.db.set_trace_callback(seen.append)
    j.record(row("A/USDT"), {"id": "1", "status": "watch"}, as_of=NOW)
    j.pruning.join(20)
    assert not any("DELETE" in q for q in seen)
    left = {r[0] for r in j.db.execute("SELECT symbol FROM snapshots")}
    assert left == {f"NEW{i}" for i in range(5)} | {"A/USDT"}
    assert j.db.execute("SELECT COUNT(*) FROM transitions WHERE observed_at < ?", (NOW - 90 * DAY,)).fetchone()[0] == 0
    first = j.pruning
    j.record(row("B/USDT"), {"id": "2", "status": "watch"}, as_of=NOW + 60)
    assert j.pruning is first                                  # once a day
    j.close()


def test_old_snapshots_are_found_in_the_index_not_the_table(tmp_path):
    j = OpportunityJournal(path=tmp_path / "o.db")
    plan = " ".join(r[3] for r in j.db.execute(
        "EXPLAIN QUERY PLAN SELECT rowid FROM snapshots INDEXED BY sqlite_autoindex_snapshots_1 WHERE candle < 5"))
    assert "COVERING INDEX" in plan
    assert prune(j.path, NOW) == 0
    j.close()


def test_signal_ages_come_from_each_markets_latest_change(tmp_path, monkeypatch):
    monkeypatch.setattr(signal_log, "_DB_PATH", tmp_path / "s.db")

    async def go():
        log = signal_log.SignalLog()
        await log.init()
        db = sqlite3.connect(tmp_path / "s.db")
        db.executemany("INSERT INTO signal_events(symbol,timeframe,signal,prev_signal,regime,price,timestamp) "
                       "VALUES (?,?,?,?,'X',1,?)",
                       [("A", "4h", "WAIT", None, 10), ("A", "4h", "LONG", "WAIT", 20), ("A", "4h", "LONG", "LONG", 30),
                        ("A", "1d", "WAIT", None, 40), ("B", "4h", "TRIM", "TRIM", 50)])
        db.commit()
        db.close()
        try:
            return await log.get_signal_first_seen_map()
        finally:
            await log._db.close()
    assert asyncio.run(go()) == {("A", "4h"): ("LONG", 20.0), ("A", "1d"): ("WAIT", 40.0)}


def test_request_addresses_are_not_logged():
    import main  # noqa: F401
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
