"""Long background reads of the HyperLens database leave the shared connection free (hl_persistence._reading)."""
import sqlite3

import pytest

import hl_persistence as hp


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(hp, "_DB_PATH", str(tmp_path / "hl.db"))
    monkeypatch.setattr(hp, "_conn", None)
    c = hp._get_conn()
    c.executemany("INSERT INTO snapshots (address, timestamp, account_value, positions_json) VALUES (?, ?, ?, '[]')",
                  [("a", 10, 900), ("a", 100, 5), ("a", 200, 7), ("b", 150, 3)])
    c.commit()
    hp.save_position_changes([("a", 1, 50, "BTC", 0, 1, 9), ("a", 1, 150, "ETH", 0, 2, 9)])
    yield c
    c.close()


def test_the_long_reads_do_not_touch_the_shared_connection(db):
    seen = []
    db.set_trace_callback(seen.append)
    assert hp.max_account_values(50) == {"a": 7, "b": 3}
    assert hp.load_position_changes(100) == {"a": [(1, 150, "ETH", 0, 2, 9)]}
    assert seen == []


def test_the_reading_connection_cannot_write_and_is_closed(db):
    with hp._reading() as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM snapshots")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


def test_account_values_are_read_in_table_order(db):
    seen = []
    real = sqlite3.connect

    class Spy(sqlite3.Connection):
        def execute(self, sql, *a):
            if "MAX(account_value)" in sql:
                seen.extend(r[3] for r in super().execute("EXPLAIN QUERY PLAN " + sql, *a))
            return super().execute(sql, *a)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(hp.sqlite3, "connect", lambda *a, **k: real(*a, factory=Spy, **k))
        hp.max_account_values(0)
    assert seen and not any("INDEX" in step and "snapshots" in step for step in seen)


def snaps(n, ts):
    from collections import deque
    from types import SimpleNamespace
    return {f"w{i}": deque([SimpleNamespace(timestamp=ts, account_value=float(i), positions=[])]) for i in range(n)}


def test_the_hourly_save_runs_off_the_event_loop_and_stores_every_wallet(db):
    seen = []
    db.set_trace_callback(seen.append)
    t = hp.save_snapshots_in_background(snaps(25, 1000))
    t.join(10)
    assert seen == []                                          # the shared connection was not used
    assert db.execute("SELECT COUNT(*) FROM snapshots WHERE timestamp = 1000").fetchone()[0] == 25


def test_only_one_background_save_at_a_time(db, monkeypatch):
    import threading
    gate = threading.Event()
    monkeypatch.setattr(hp, "_write_snapshots", lambda path, rows: gate.wait(5))
    first = hp.save_snapshots_in_background(snaps(1, 1))
    assert hp.save_snapshots_in_background(snaps(1, 2)) is None
    gate.set()
    first.join(5)


def test_the_start_up_load_returns_recent_readings(db):
    import time
    hp.save_snapshots(snaps(3, time.time() - 60))
    got = hp.load_snapshots(6)
    assert sorted(got) == ["w0", "w1", "w2"] and got["w2"][0]["account_value"] == 2.0
