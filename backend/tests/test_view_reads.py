"""A chart someone opened does not wait for background work (data_fetcher.fetch_for_view, market_history._off)."""
import asyncio
import threading
import time

import numpy as np

import data_fetcher as df
import hl_calls
import market_history


def series(n, last=1.0):
    a = np.arange(n, dtype=float)
    return {k: (a if k == "timestamp" else a * 0 + last) for k in ("timestamp", "open", "high", "low", "close", "volume")}


def setup(monkeypatch, stored, delay, answer, wait=0.05):
    calls = []

    async def fetch(symbol, timeframe, limit=None, consumer="scanner", **kw):
        calls.append(consumer)
        await asyncio.sleep(delay)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(df, "fetch_ohlcv", fetch)
    monkeypatch.setattr(df._ohlcv_store, "get", lambda s, tf: stored)
    monkeypatch.setattr(df, "VIEW_WAIT_S", wait)
    df._view_reads.clear()
    return calls


def test_a_quick_read_is_used_and_a_slow_one_gives_the_stored_series(monkeypatch):
    old, new = series(100, 1.0), series(101, 2.0)
    calls = setup(monkeypatch, old, 0, new)
    assert asyncio.run(df.fetch_for_view("A/USDT", "1d")) is new and calls == ["view"]
    setup(monkeypatch, old, 0.4, new)

    async def slow():
        t = time.monotonic()
        got = await df.fetch_for_view("A/USDT", "1d")
        took = time.monotonic() - t
        again = asyncio.create_task(df.fetch_for_view("A/USDT", "1d"))
        await asyncio.sleep(0.01)
        assert len(df._view_reads) == 1                       # one read shared by both views, still running
        await again
        await asyncio.sleep(0.4)
        return got, took
    got, took = asyncio.run(slow())
    assert got is old and took < 0.3 and not df._view_reads


def test_without_a_stored_series_the_view_waits_and_a_failure_falls_back(monkeypatch):
    new = series(300)
    setup(monkeypatch, None, 0.15, new)
    assert asyncio.run(df.fetch_for_view("A/USDT", "4h")) is new
    setup(monkeypatch, series(10), 0.15, new)
    assert asyncio.run(df.fetch_for_view("A/USDT", "4h")) is new
    old = series(100)
    setup(monkeypatch, old, 0, RuntimeError("down"))
    assert asyncio.run(df.fetch_for_view("A/USDT", "1d")) is old


def test_a_view_never_queues_for_the_budget():
    b = hl_calls.Budget(per_min=60, burst=100)
    b.charge("other", 400)                                     # the background has used it all up
    assert b.try_take("scanner", 30) > 0
    assert b.try_take("view", 30) == 0.0


def test_market_history_work_leaves_the_shared_threads_free():
    seen = []

    def heavy():
        seen.append(threading.current_thread().name)
        time.sleep(0.15)

    async def run():
        jobs = [asyncio.ensure_future(market_history._off(heavy)) for _ in range(3)]
        t = time.monotonic()
        await asyncio.to_thread(lambda: None)                  # what an address lookup needs
        free = time.monotonic() - t
        await asyncio.gather(*jobs)
        return free
    assert asyncio.run(run()) < 0.1
    assert {n.rsplit("_", 1)[0] for n in seen} == {"market-history"} and len(set(seen)) == 1
