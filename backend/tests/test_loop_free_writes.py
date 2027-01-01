"""The cohort sweep and the opportunity journal write from their own threads: nothing on the event loop waits for the disk."""
import asyncio
import json
import threading

from cohorts.store import Store
from cohorts.sweeper import Sweeper, TokenBucket
from opportunity_journal import OpportunityJournal


class Source:
    weight = 2

    async def fetch(self, address):
        await asyncio.sleep(0)
        return 20_000.0, [("BTC", 10_000.0, True)]


class Watched:
    """A store that notes the thread of every call."""
    def __init__(self, st):
        self.st, self.threads = st, {}

    def __getattr__(self, name):
        fn = getattr(self.st, name)

        def call(*a, **k):
            self.threads.setdefault(name, set()).add(threading.get_ident())
            return fn(*a, **k)
        return call


def test_the_sweep_never_touches_the_store_on_the_event_loop(tmp_path, monkeypatch):
    import cohorts.sweeper as mod
    monkeypatch.setattr(mod, "BATCH", 7)
    st = Store(str(tmp_path / "c.db"))
    st.update_registry([(f"0x{i:03d}", 50_000.0, 2e6) for i in range(40)], now=0)
    w = Watched(st)
    asyncio.run(Sweeper(w, Source(), TokenBucket(1e9), respect_quiet=False).run_once())
    assert {"open_run", "due", "previous", "save_states", "load_states", "write_recent", "close_run"} <= set(w.threads)
    assert all(threading.get_ident() not in ids for ids in w.threads.values()), w.threads
    # Workers keep reading while a batch is saved: every reading is stored and counted once.
    assert st.db.execute("SELECT COUNT(*) FROM wallet_state_latest").fetchone()[0] == 40
    assert st.runs(1)[0]["polled"] == 40


def test_a_read_does_not_wait_for_another_threads_write(tmp_path):
    st = Store(str(tmp_path / "c.db"))
    st.update_registry([("0xa", 1.0, 1.0)], now=0)
    held, go = threading.Event(), threading.Event()

    def write():
        st.db.execute("UPDATE wallets SET active = 0")
        held.set()
        go.wait(10)
        st.db.commit()
    t = threading.Thread(target=write)
    t.start()
    held.wait(10)
    assert st.registry_size() == 1            # the last committed state, at once
    go.set()
    t.join()
    assert st.registry_size() == 0


def row(i):
    return {"symbol": f"S{i}/USDT", "timeframe": "4h", "signal_bar_close_time": 100.0, "decision_version": "v"}


def test_the_journal_writes_a_pass_in_one_go_off_the_loop(tmp_path):
    j = OpportunityJournal(path=tmp_path / "o.db")
    seen = []
    j.db.set_trace_callback(seen.append)
    for i in range(20):
        assert j.record(row(i), {"id": str(i), "status": "confirmed"}, as_of=1, later=True)
    assert not any(q.startswith(("INSERT", "BEGIN")) for q in seen)
    j.write_later().result(10)
    assert j.write_later() is None
    assert not j.record(row(3), {"id": "3", "status": "confirmed"}, as_of=2, later=True)      # unchanged: nothing kept
    assert j.write_later() is None
    for table in ("snapshots", "states", "transitions"):
        assert j.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 20
    assert json.loads(j.db.execute("SELECT payload FROM states WHERE symbol='S3/USDT'").fetchone()[0])["id"] == "3"
    j.close()


def test_rows_that_could_not_be_written_are_recorded_again(tmp_path):
    j = OpportunityJournal(path=tmp_path / "o.db")
    good, j.path = j.path, tmp_path / "missing" / "o.db"
    j.record(row(1), {"id": "1", "status": "confirmed"}, as_of=1, later=True)
    j.write_later().result(10)
    j.path = good
    assert j.record(row(1), {"id": "1", "status": "confirmed"}, as_of=2, later=True)
    j.write_later().result(10)
    assert j.db.execute("SELECT COUNT(*) FROM transitions").fetchone()[0] == 1
    j.close()


def test_coverage_counts_through_the_index_and_matches_the_table(tmp_path):
    st = Store(str(tmp_path / "c.db"))
    put = lambda ts, c, s: st.db.execute("INSERT INTO cohort_snapshots (ts, dimension, cohort, symbol, data) VALUES (?,?,?,?,'{}')",
                                         (ts, "pnl", c, s))
    assert st.coverage() == {"since": None, "readings": 0, "symbol_readings": 0}
    for ts in (100, 200, 300):
        for c in ("A", "B"):
            put(ts, c, "")
    for ts in (100, 300):
        put(ts, "A", "BTC")
        put(ts, "B", "SOL")
    assert st.coverage() == {"since": 100, "readings": 3, "symbol_readings": 2}
    plans = [r[3] for r in st.db.execute("EXPLAIN QUERY PLAN SELECT ts FROM cohort_snapshots INDEXED BY idx_cs_series "
                                         "WHERE dimension = 'pnl' AND cohort = 'A' AND symbol = ''")]
    assert any("COVERING INDEX" in p for p in plans)


def test_the_cohort_routes_read_the_store_off_the_loop(tmp_path, monkeypatch):
    import cohorts.sweeper as mod
    import main
    w = Watched(Store(str(tmp_path / "c.db")))
    monkeypatch.setattr(mod, "_store", w)
    main._COIN_POS_CACHE.clear()

    async def go():
        await main.cohorts_latest(None, None)
        await main.cohorts_status()
        await main.cohorts_divergence(None)
        await main.cohorts_history("pnl", None, None, 30)
        await main.coin_positioning("BTC", 30)
        await main.coin_positioning_recent("BTC", 24)
    asyncio.run(go())
    assert {"latest_ts", "coverage", "runs", "history_all", "coin_history", "recent_history"} <= set(w.threads)
    assert all(threading.get_ident() not in ids for ids in w.threads.values()), w.threads
    main._COIN_POS_CACHE.clear()


def test_position_changes_and_opens_are_saved_from_the_writer_thread(tmp_path, monkeypatch):
    import convergence
    import hl_persistence as hp
    monkeypatch.setattr(hp, "_DB_PATH", str(tmp_path / "hl.db"))
    monkeypatch.setattr(hp, "_conn", None)
    used = []

    def note(write):
        return hp.write_later(lambda conn: (used.append(threading.get_ident()), write(conn)))
    t = convergence.Tracker(hp._get_conn(), clock=lambda: 2000.0, later=note)
    t.observe("a", "profitable", 1000, [])
    t.check(t.observe("a", "profitable", 1100, [{"coin": "BTC", "side": "long", "entry_px": 1, "size_usd": 5, "mark_px": 1}]))
    hp.write_later(lambda conn: hp.save_position_changes([("a", 1, 50, "BTC", 0, 1, 9)], conn)).result(10)
    assert used and threading.get_ident() not in used
    assert [o["entry_px"] for o in t.opens_for("BTC", 0)] == [1.0]
    assert hp.load_position_changes(0) == {"a": [(1, 50, "BTC", 0, 1, 9)]}
    hp._conn.close()


def test_changes_that_could_not_be_saved_are_kept_for_the_next_batch(tmp_path, monkeypatch):
    import hl_intelligence as hl
    import hl_persistence as hp
    monkeypatch.setattr(hp, "_DB_PATH", str(tmp_path / "hl.db"))
    monkeypatch.setattr(hp, "_conn", None)
    monkeypatch.setattr(hl, "_roster", [])
    monkeypatch.setattr(hl, "_last_db_save_at", 1e12)
    monkeypatch.setattr(hl, "_observe_opens", lambda e: None)
    row = ("a", 1, 50, "BTC", 0, 1, 9)
    monkeypatch.setattr(hl, "_pending_changes", [row])
    hp._get_conn().execute("ALTER TABLE position_changes RENAME TO away")
    hl._after_positions_update()
    hp._writer.submit(lambda: None).result(10)
    assert hl._pending_changes == [row]
    hp._get_conn().execute("ALTER TABLE away RENAME TO position_changes")
    hl._after_positions_update()
    hp._writer.submit(lambda: None).result(10)
    assert hl._pending_changes == [] and hp.load_position_changes(0) == {"a": [row[1:]]}
    hp._conn.close()
