"""Closed trades by where the market stood when each was opened."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import trade_market as tm


def days(n, share_from, drop_at=None):
    """n days from day 20000: BTC rises 1 a day (so it is over its band) and falls to 1 from drop_at; the uptrend
    share is 0.6 from share_from on, 0.2 before. Row: [day, coins, up, overheated, .., .., .., btc]."""
    return [[20000 + i, 100, 0.6 if i >= share_from else 0.2, 0.0, 0.0, 0.4, 1.0,
             1.0 if drop_at is not None and i >= drop_at else 1000.0 + i] for i in range(n)]


def trip(day, side="long", pnl=10.0, hour=12, **kw):
    return {"side": side, "pnl": pnl, "opened_at": (20000 + day) * 86400 + hour * 3600, "partial": False, **kw}


def rows(out):
    return {r["key"]: r for r in out["rows"]}


class ByMarket(unittest.TestCase):
    def setUp(self):
        tm._cache.clear()

    def test_a_trade_counts_under_the_last_closed_day(self):
        d = days(300, share_from=250)
        out = rows(tm.by_market([trip(250), trip(251, pnl=-4.0), trip(252, "short", 3.0)], d))
        # Day 250 is the first broad day; a trade opened during it could not know that yet.
        self.assertEqual(out["broad_off"]["long"], {"n": 1, "wins": 1, "pnl": 10.0})
        self.assertEqual(out["broad_on"]["long"], {"n": 1, "wins": 0, "pnl": -4.0})
        self.assertEqual(out["broad_on"]["short"], {"n": 1, "wins": 1, "pnl": 3.0})
        self.assertEqual(out["btc_over"]["long"]["n"], 2)

    def test_btc_under_its_band_from_the_day_after_the_close_that_fell(self):
        d = days(300, share_from=0, drop_at=280)
        out = rows(tm.by_market([trip(280), trip(281)], d))
        self.assertEqual(out["btc_over"]["long"]["n"], 1)
        self.assertEqual(out["btc_under"]["long"]["n"], 1)

    def test_partial_trades_and_days_without_a_record_are_left_out(self):
        d = days(300, share_from=0)
        out = tm.by_market([trip(200, partial=True), trip(302), trip(310), dict(trip(200), opened_at=None)], d)
        self.assertEqual(out["n"], 1)                # day 301 is missing: two days back is used; ten days back is not
        self.assertEqual(tm.by_market([trip(1)], [])["n"], 0)


if __name__ == "__main__":
    unittest.main()
