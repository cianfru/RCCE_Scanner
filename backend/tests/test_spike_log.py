"""The spike log (docs/reviews/spike-short-forward-test.md) on a made-up exchange."""
import asyncio

import pytest

import spike_log as sl

H, D, S = 3600, 86400, sl.START


class Exchange:
    def __init__(self, shocks=(), fail=()):
        self.shocks, self.fail, self.delisted = dict(shocks), set(fail), False

    async def __call__(self, body, weight):
        if body["type"] == "meta":
            return {"universe": [{"name": "INIT"}, {"name": "OLD", "isDelisted": True}]}
        if body["type"] == "fundingHistory":
            a = -(-body["startTime"] // 3_600_000)
            return [{"time": h * 3_600_000, "fundingRate": "0.0001"} for h in range(a, body["endTime"] // 3_600_000 + 1)][:500]
        q = body["req"]
        assert q["coin"] == "INIT"
        if "INIT" in self.fail:
            raise OSError("down")
        out = []
        for h in range(q["startTime"] // 3_600_000, q["endTime"] // 3_600_000 + 1):
            up = 1 + self.shocks.get(h * H, 0)
            out.append({"t": h * 3_600_000, "o": "1", "h": str(max(1, up)), "l": str(min(1, up)), "c": str(up), "v": "100000"})
        return out


@pytest.fixture
def db(tmp_path):
    c = sl.connect(tmp_path / "s.db")
    yield c
    c.close()


def go(db, ex, now):
    return asyncio.run(sl.sweep(db, ex, now))


def test_waits_for_the_24_hours_then_logs_once(db):
    ex = Exchange({S + 5 * H: .25})
    assert go(db, ex, S + D + 2 * H)["new"] == 0           # entered at 06:00, not settled at this midnight
    assert go(db, ex, S + 2 * D + 2 * H)["new"] == 1
    assert go(db, ex, S + 2 * D + 3 * H)["new"] == 0
    r = sl.status(db)["spikes"][0]
    assert r["t"] == S + 6 * H and r["side"] == -1 and abs(r["net"] - (0.0024 - 0.004)) < 1e-9


def test_before_the_start_never_counts_and_gap_holds_across_sweeps(db):
    ex = Exchange({S - 5 * H: .3, S + 20 * H: .3, S + 30 * H: .3, S + 50 * H: -.3})
    for d in range(2, 6):
        go(db, ex, S + d * D + 2 * H)
    assert [(r["t"] - S) // H for r in sl.status(db)["spikes"]] == [51, 21]
    assert sl.status(db)["shorts"]["n"] == 1 and sl.status(db)["longs"]["n"] == 1


def test_one_late_sweep_equals_daily_sweeps(tmp_path):
    ex = Exchange({S + h * H: .3 for h in (20, 30, 50, 200, 230)})
    a, b = sl.connect(tmp_path / "a.db"), sl.connect(tmp_path / "b.db")
    for d in range(1, 14):
        go(a, ex, S + d * D + 2 * H)
    go(b, ex, S + 13 * D + 2 * H)
    for t in ("spikes", "ordinary"):
        x, y = ([[round(v, 9) if isinstance(v, float) else v for v in r] for r in c.execute(f"SELECT * FROM {t}")] for c in (a, b))
        assert x and x == y


def test_a_failed_coin_is_retried_without_losing_spikes(db):
    ex = Exchange({S + 5 * H: .25}, fail={"INIT"})
    assert go(db, ex, S + 2 * D + 2 * H) == {"new": 0, "failed": 1}
    ex.fail.clear()
    assert go(db, ex, S + 2 * D + 3 * H) == {"new": 1, "failed": 0}


def test_verdict_only_at_forty(db):
    row = lambda i, net: ("C", S + i * D, -1, .2, 2e6, 0, 1, net, .1, 0, net)
    db.executemany("INSERT INTO spikes VALUES (?,?,?,?,?,?,?,?,?,?,?)", [row(i, .1 if i % 5 else -.1) for i in range(39)])
    db.execute("INSERT INTO ordinary VALUES ('C', ?, 0.0)", (S,))
    assert sl.status(db)["verdict"] is None
    db.executemany("INSERT INTO spikes VALUES (?,?,?,?,?,?,?,?,?,?,?)", [row(39, .1), row(40, -1.0)])
    s = sl.status(db)
    assert s["shorts"]["n"] == 40 and s["verdict"]["met"]      # the 41st does not count
