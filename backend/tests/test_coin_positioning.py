"""The coin page's long/short record: profitable and proven traders, rebuild markers."""
import asyncio
import json
import os
import sqlite3
import time
from unittest import mock

import pytest

from cohorts.store import Store
from cohorts.sweeper import Sweeper, TokenBucket


def _store(tmp_path):
    return Store(str(tmp_path / "c.db"))


@pytest.fixture
def hl_db(tmp_path):
    import hl_persistence as hp
    with mock.patch.object(hp, "_DB_PATH", str(tmp_path / "hl.db")), mock.patch.object(hp, "_conn", None):
        yield hp
        if hp._conn is not None:
            hp._conn.close()


def test_roster_rebuilds_count_who_joined_and_left(hl_db):
    hp = hl_db
    t = int(time.time()) - 7200
    assert hp.save_roster_rebuild(t, ["a", "b", "c"]) == (None, None)
    assert hp.save_roster_rebuild(t + 3600, ["b", "c", "d", "e"]) == (2, 1)
    assert hp.load_roster_rebuilds(0) == [(t, 3, None, None, None), (t + 3600, 4, 2, 1, None)]


def test_past_rebuilds_are_estimated_from_first_snapshots(hl_db):
    hp = hl_db
    conn = hp._get_conn()
    h0 = int(time.time() // 3600) * 3600 - 50 * 3600
    rows = [(f"old{i}", h0 + t * 3600) for i in range(10) for t in range(30)]      # tracked all along
    rows += [(f"flat{i}", h0 + 2 * 3600 + 60 + t * 7200) for i in range(8) for t in range(14)]  # flat: read
    #   every 2 h, so their oldest snapshot after the 30-day cut is hours after the oldest of all: no marker
    rows += [(f"new{i}", h0 + 20 * 3600 + 120) for i in range(6)]                   # six joined at hour 20
    rows += [("lone", h0 + 25 * 3600)]                                              # one: no marker
    conn.executemany("INSERT INTO snapshots (address, timestamp, account_value, positions_json) "
                     "VALUES (?, ?, 0, '[]')", rows)
    hp.save_roster_rebuild(h0 + 40 * 3600, ["x"])
    assert hp.load_roster_rebuilds(0)[:-1] == [(h0 + 20 * 3600, None, 6, None, None)]


def test_the_switch_to_new_roster_rules_is_marked_once(hl_db):
    hp = hl_db
    b = int(time.time() // 14400) * 14400 - 10 * 14400
    row = {"coin:BTC": {"long": 1, "short": 0, "long_usd": 1.0, "short_usd": 0.0}}
    hp.save_trader_lean(b, row)                       # rules version 1: roster_version NULL
    hp.save_trader_lean(b + 14400, row, 2)
    hp.save_trader_lean(b + 28800, row, 2)
    hp.save_roster_rebuild(b + 40000, ["a"])
    assert hp.load_roster_rebuilds(0)[0] == (b + 14400, None, None, None, "rules")


def test_rules_marker_when_a_restart_left_both_versions_at_the_switch_close(hl_db):
    hp = hl_db
    b = int(time.time() // 14400) * 14400 - 10 * 14400
    two = {"coin:BTC": {"long": 1, "short": 0, "long_usd": 1.0, "short_usd": 0.0},
           "coin:PURR": {"long": 1, "short": 0, "long_usd": 1.0, "short_usd": 0.0}}
    hp.save_trader_lean(b, two)
    hp.save_trader_lean(b + 14400, two)                                    # old process
    hp.save_trader_lean(b + 14400, {"coin:BTC": two["coin:BTC"]}, 2)       # new process rewrote part of it
    hp.save_trader_lean(b + 28800, {"coin:BTC": two["coin:BTC"]}, 2)
    hp.save_roster_rebuild(b + 40000, ["a"])
    assert [r for r in hp.load_roster_rebuilds(0) if r[4] == "rules"] == [(b + 14400, None, None, None, "rules")]


def test_prefix_reads_stay_on_the_close_key(hl_db):
    hp = hl_db
    plan = " ".join(str(r) for r in hp._get_conn().execute(
        "EXPLAIN QUERY PLAN SELECT bar_close, grp, long, short, long_usd, short_usd FROM trader_lean "
        "WHERE +grp >= ? AND +grp < ? AND bar_close >= ? ORDER BY bar_close", ("coin:", "coin:\uffff", 0)))
    assert "idx_tl_grp" not in plan
    one = " ".join(str(r) for r in hp._get_conn().execute(
        "EXPLAIN QUERY PLAN SELECT bar_close FROM trader_lean WHERE grp = ? AND bar_close >= ?", ("coin:BTC", 0)))
    assert "idx_tl_grp" in one


def test_a_restart_does_not_rewrite_a_recorded_close(hl_db, monkeypatch):
    import hl_intelligence as hl
    import scan_schedule
    hp = hl_db
    now = time.time()
    bar = int(scan_schedule.last_bar_close(now)) - scan_schedule.SETTLE_SECONDS
    hp.save_trader_lean(bar, {"coin:BTC": {"long": 7, "short": 0, "long_usd": 7.0, "short_usd": 0.0}}, 2)
    monkeypatch.setattr(hl, "_last_lean_bar", 0)
    monkeypatch.setattr(hl, "_roster", ["w"])
    monkeypatch.setattr(hl, "_mp_book", {"e": {"BTC": -5.0}})
    monkeypatch.setattr("activity.is_active", lambda: True)
    assert asyncio.run(hl.record_lean_at_bar_close(now)) is False
    assert hp.load_coin_lean("BTC", 0)[1] == {bar: (7, 0, 7.0, 0.0)}


def test_coin_lean_zero_fills_closes_where_nobody_held_the_coin(hl_db):
    hp = hl_db
    b = int(time.time()) - 28800
    hp.save_trader_lean(b, {"coin:BTC": {"long": 3, "short": 1, "long_usd": 30.0, "short_usd": 5.0},
                            "coin:BTCX": {"long": 9, "short": 9, "long_usd": 9.0, "short_usd": 9.0}})
    hp.save_trader_lean(b + 14400, {"coin:ETH": {"long": 1, "short": 0, "long_usd": 1.0, "short_usd": 0.0}})
    bars, vals = hp.load_coin_lean("BTC", 0)
    assert bars == [b, b + 14400] and vals == {b: (3, 1, 30.0, 5.0)}


def test_endpoint_has_the_proven_traders_only(monkeypatch):
    from fastapi.testclient import TestClient
    import proven_service
    import main
    bar = int(time.time() // 14400) * 14400 - 14400
    rows = [[bar - 14400 + 1200, 2, 0, 9, 0], [bar + 1200 - 7200, 9, 9, 9, 9], [bar + 1200, 3, 1, 8, 4]]
    monkeypatch.setattr(proven_service, "_coins", {"BTC": json.dumps(rows)})
    main._COIN_POS_CACHE.clear()
    body = TestClient(main.app).get("/api/coin-positioning?coin=BTC/USDT&days=7").json()
    assert body["coin"] == "BTC" and body["covered"] is True and list(body["groups"]) == ["proven"]
    w = body["groups"]["proven"]                            # the first hourly reading after each close, then the latest
    assert w["t"] == [bar - 13200, bar + 1200, bar + 1200] and w["ln"] == [2, 3, 3] and w["live"] is True


def test_endpoint_cache_is_bounded_and_builder_dex_coins_are_not_covered(monkeypatch):
    from fastapi.testclient import TestClient
    import main
    main._COIN_POS_CACHE.clear()
    monkeypatch.setattr(main, "_coin_positioning_body",
                        lambda c, d, now: {"coin": c, "days": d, "groups": {}})
    c = TestClient(main.app)
    for i in range(main._COIN_POS_CACHE_MAX + 10):
        assert c.get(f"/api/coin-positioning?coin=C{i}&days=7").json()["coin"] == f"C{i}"
    assert len(main._COIN_POS_CACHE) == main._COIN_POS_CACHE_MAX
    assert c.get("/api/coin-positioning?coin=xyz:GOLD").json()["covered"] is False
    assert c.get("/api/coin-positioning?coin=BTC&days=180").status_code == 422


def test_recent_endpoint_is_hourly_and_appends_the_live_point(monkeypatch):
    from fastapi.testclient import TestClient
    import main
    import proven_service
    t = int(time.time()) - 5400
    monkeypatch.setattr(proven_service, "_coins", {"BTC": json.dumps([[t - 90000, 7, 7, 7, 7], [t, 1, 1, 300, 50]])})
    main._COIN_POS_CACHE.clear()
    body = TestClient(main.app).get("/api/coin-positioning/recent?coin=BTC&hours=24").json()
    assert list(body["groups"]) == ["proven"] and body["covered"] is True
    w = body["groups"]["proven"]
    assert w["t"] == [t, t] and w["ln"] == [1, 1] and w["live"] is True and w["slot_s"] == 3600
    monkeypatch.setattr(proven_service, "_coins", {})
    monkeypatch.setattr(proven_service, "_body", None)      # before the first reading
    main._COIN_POS_CACHE.clear()
    w = TestClient(main.app).get("/api/coin-positioning/recent?coin=BTC").json()["groups"]["proven"]
    assert w["t"] == [] and w["live"] is False


def test_traders_as_a_whole_are_counted_once_each(monkeypatch):
    import hl_intelligence as hl
    # Three traders hold positions: one long two coins, one short, one hedged to zero; a fourth is counted, flat.
    monkeypatch.setattr(hl, "_mp_book", {"a": {"BTC": 50.0, "ETH": 10.0}, "b": {"SOL": -20.0}, "c": {"BTC": 5.0, "ETH": -5.0}})
    monkeypatch.setattr(hl, "_mp_counted", {"a", "b", "c", "d"})
    assert hl.profitable_traders_counts() == {"counted": 4, "positioned": 3, "long": 1, "short": 1}
    monkeypatch.setattr(hl, "_mp_book", {})
    monkeypatch.setattr(hl, "_mp_counted", set())
    assert hl.profitable_traders_counts() == {"counted": 0, "positioned": 0, "long": 0, "short": 0}


def test_the_close_stores_the_traders_beside_the_positions(hl_db, monkeypatch):
    import hl_intelligence as hl
    import scan_schedule
    hp = hl_db
    now = time.time()
    bar = int(scan_schedule.last_bar_close(now)) - scan_schedule.SETTLE_SECONDS
    monkeypatch.setattr(hl, "_last_lean_bar", bar - 14400)
    monkeypatch.setattr(hl, "_roster", ["w"])
    monkeypatch.setattr(hl, "_mp_book", {"e": {"BTC": -5.0}, "f": {"BTC": 3.0, "ETH": 2.0}})
    monkeypatch.setattr(hl, "_mp_counted", {"e", "f", "g"})
    monkeypatch.setattr("activity.is_active", lambda: True)
    assert asyncio.run(hl.record_lean_at_bar_close(now)) is True
    assert hp.load_trader_counts(bar, bar) == [(bar, 3, 2, 1, 1)]
    assert hp.load_coin_lean("BTC", 0)[1][bar][:2] == (1, 1)      # positions per coin, as before


def test_trader_counts_round_trip_and_age_out(hl_db):
    hp = hl_db
    now = int(time.time())
    hp.save_trader_counts(now - 14400, {"counted": 590, "positioned": 410, "long": 100, "short": 300}, 3)
    hp.save_trader_counts(now - 14400, {"counted": 591, "positioned": 411, "long": 101, "short": 301}, 3)   # same bar
    assert hp.load_trader_counts(now - 20000, now) == [(now - 14400, 591, 411, 101, 301)]
    hp.save_trader_counts(now - 401 * 86400, {"counted": 1, "positioned": 1, "long": 1, "short": 0})
    hp.save_trader_counts(now, {"counted": 2, "positioned": 2, "long": 2, "short": 0})
    assert [r[0] for r in hp.load_trader_counts(0, now)] == [now - 14400, now]
