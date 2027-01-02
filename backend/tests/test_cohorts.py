import asyncio
import os
import tempfile
import unittest

from cohorts.assign import Position, WalletState, aggregate, equity_cohort, in_focus, on_record, pnl_cohort
from cohorts.source import RateLimited, parse
from cohorts.store import Store
from cohorts.sweeper import CHECK_EVERY_S, CHECK_JITTER_S, Sweeper, TokenBucket, quiet_until, schedule


class AssignTests(unittest.TestCase):
    def test_equity_boundaries(self):
        cases = [(0, "Shrimp"), (249.99, "Shrimp"), (250, "Fish"), (9_999, "Fish"), (10_000, "Dolphin"),
                 (50_000, "Apex Predator"), (100_000, "Small Whale"), (500_000, "Whale"), (1e6, "Tidal Whale"),
                 (5e6, "Leviathan"), (3e9, "Leviathan"), (-5, "Shrimp")]
        for v, name in cases:
            self.assertEqual(equity_cohort(v), name, v)
        self.assertIsNone(equity_cohort(None))

    def test_pnl_boundaries(self):
        cases = [(-5e6, "Giga-Rekt"), (-1e6, "Full Rekt"), (-100e3, "Semi-Rekt"), (-10e3, "Exit Liquidity"),
                 (-0.01, "Exit Liquidity"), (0, "Humble Earner"), (10e3, "Grinder"), (100e3, "Smart Money"),
                 (1e6, "Money Printer"), (-1_000_000.01, "Giga-Rekt")]
        for v, name in cases:
            self.assertEqual(pnl_cohort(v), name, v)

    def test_aggregation_math(self):
        now = 1_000_000.0
        old, young = now - 3 * 86400, now - 3600
        states = [
            WalletState("a", 2_000_000, 150_000, [Position("BTC", 300_000, True, old), Position("ETH", 100_000, False, young)]),
            WalletState("b", 3_000_000, 500_000, [Position("BTC", 100_000, False, young)]),
            WalletState("c", 1_500_000, 120_000, []),                                   # no positions
            WalletState("mm", 2_000_000, 150_000, [Position(f"C{i}", 1_000, True, old) for i in range(30)]),  # market maker
        ]
        rows = {(r["dimension"], r["cohort"], r["symbol"]): r for r in aggregate(states, now, ["BTC"])}
        g = rows[("equity", "Tidal Whale", None)]
        self.assertEqual((g["wallets"], g["positioned"], g["long_wallets"], g["short_wallets"]), (3, 2, 1, 1))
        self.assertEqual((g["long_usd"], g["short_usd"], g["net_usd"]), (300_000, 200_000, 100_000))
        self.assertAlmostEqual(g["bias"], 0.2)
        self.assertAlmostEqual(g["bias_24h"], -1.0)                               # only the young shorts
        self.assertAlmostEqual(g["lev_wavg"], 500_000 / 5_000_000)
        self.assertAlmostEqual(g["lev_median"], (0.2 + 1 / 30) / 2, places=2)      # a 400K/2M, b 100K/3M
        btc = rows[("pnl", "Smart Money", "BTC")]
        self.assertEqual((btc["long_usd"], btc["short_usd"], btc["wallets"]), (300_000, 100_000, 2))
        self.assertAlmostEqual(btc["bias"], 0.5)
        self.assertNotIn(("equity", "Small Whale", "C1"), rows)                   # market maker excluded
        small = aggregate([WalletState("d", 40_000, 300_000, [Position("SOL", 50_000, True, old)])], now)
        self.assertEqual({(r["dimension"], r["cohort"]) for r in small if r["symbol"] is None},
                         {("pnl", "Smart Money")})                                # no equity row below $100K

    def test_parse(self):
        eq, ps = parse({"marginSummary": {"accountValue": "1234.5"}, "assetPositions": [
            {"position": {"coin": "kPEPE", "szi": "-100", "positionValue": "50.5", "entryPx": "0.4"}},
            {"position": {"coin": "BTC", "szi": "0.0"}}]})
        self.assertEqual(eq, 1234.5)
        self.assertEqual(ps, [("KPEPE", 50.5, False, 100.0)])                    # size kept for change detection


class Clock:
    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t

    async def sleep(self, s):
        self.t += max(0.0, s)


class BucketTests(unittest.TestCase):
    def test_rate_and_penalty(self):
        c = Clock()
        b = TokenBucket(600, capacity=10, clock=c, sleep=c.sleep)            # 10 weight per second

        async def spend(n):
            for _ in range(n):
                await b.take(2)
        asyncio.run(spend(5))                                                 # capacity covers the first 10
        self.assertEqual(c.t, 0)
        asyncio.run(spend(50))                                                # 100 weight at 10/s
        self.assertAlmostEqual(c.t, 10.0, places=6)
        b.penalize(300)
        t0 = c.t
        asyncio.run(spend(5))                                                 # half rate: 10 weight in 2s
        self.assertAlmostEqual(c.t - t0, 2.0, places=6)
        c.t += 400
        b._refill()
        b.tokens = 0
        t0 = c.t
        asyncio.run(spend(5))                                                 # penalty over: full rate again
        self.assertAlmostEqual(c.t - t0, 1.0, places=6)


class ScheduleTests(unittest.TestCase):
    def test_focus_and_daily_checks(self):
        self.assertTrue(in_focus(100_000, None))                                  # whale
        self.assertTrue(in_focus(10_000, 100_000))                                # proven trader
        self.assertFalse(in_focus(9_999, 5e6))                                    # proven, but too little in perps
        self.assertFalse(in_focus(99_999, 99_999))
        self.assertEqual([on_record(1e6, None), on_record(10_000, 100_000), on_record(999_999, 99_999)], [True, True, False])
        D = 86400.0
        rec, nxt = schedule(2e6, -3e6, 10 * D + 3600, rng=lambda: 0.5)            # on the record: before the next close
        self.assertEqual((rec, nxt), (True, 11 * D - 75 * 60 + 35 * 60))
        _, nxt = schedule(2e6, -3e6, 11 * D - 60 * 60, rng=lambda: 0.0)           # read for this close: the next one
        self.assertEqual(nxt, 12 * D - 75 * 60)
        rec, nxt = schedule(2e6, -3e6, 1000.0, rng=lambda: 0.5, pinned=1)         # on HyperLens's roster: every hour once settled
        self.assertEqual((rec, nxt), (True, 1000.0 + 3600))
        focus, nxt = schedule(50_000, 20_000, 1000.0, rng=lambda: 1.0)
        self.assertEqual((focus, nxt), (False, 1000.0 + CHECK_EVERY_S + CHECK_JITTER_S))
        _, nxt = schedule(0, None, 1000.0, rng=lambda: 0.0)
        self.assertEqual(nxt, 1000.0 + CHECK_EVERY_S - CHECK_JITTER_S)

    def test_quiet_window(self):
        self.assertEqual(quiet_until(14400 * 10 + 60), 14400 * 10 + 1200)
        self.assertIsNone(quiet_until(14400 * 10 + 1500))


class Crash(Exception):
    pass


class FakeSource:
    weight = 2

    def __init__(self, fail_after=None, rate_limit_once=None):
        self.calls, self.fail_after, self.rate_limit_once = [], fail_after, rate_limit_once

    async def fetch(self, address):
        if self.rate_limit_once == address:
            self.rate_limit_once = None
            raise RateLimited()
        if self.fail_after is not None and len(self.calls) >= self.fail_after:
            raise Crash()
        self.calls.append(address)
        return (20_000.0, [("BTC", 10_000.0, True)]) if address.endswith("1") else (0.0, [])


class SweepTests(unittest.TestCase):
    def test_sweep_resume_and_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(os.path.join(d, "c.db"))
            addrs = [f"0x{i:03d}{i % 2}" for i in range(10)]
            st.update_registry([(a, 50_000.0, 200_000.0) for a in addrs], now=0)
            c = Clock(100.0)
            src = FakeSource(fail_after=9, rate_limit_once=addrs[2])
            sw = Sweeper(st, src, TokenBucket(6000, clock=c, sleep=c.sleep), clock=c, sleep=c.sleep, respect_quiet=False)
            import cohorts.sweeper as mod
            old_batch, mod.BATCH = mod.BATCH, 3
            try:
                with self.assertRaises(Crash):
                    asyncio.run(sw.run_once())
                sw._io.shutdown(wait=True)        # a batch handed over before the crash is still written
                saved = st.db.execute("SELECT COUNT(*) FROM wallet_state_latest").fetchone()[0]
                self.assertGreaterEqual(saved, 3)
                src2 = FakeSource()
                sw2 = Sweeper(st, src2, TokenBucket(6000, clock=c, sleep=c.sleep), clock=c, sleep=c.sleep, respect_quiet=False)
                info = asyncio.run(sw2.run_once())
            finally:
                mod.BATCH = old_batch
            self.assertTrue(info["resumed"])
            self.assertEqual(len(src2.calls) + saved, 10)                         # nothing polled twice
            self.assertEqual(st.db.execute("SELECT COUNT(*) FROM wallet_state_latest").fetchone()[0], 10)
            snap = st.snapshot(st.latest_ts(), dimension="pnl", symbol="")
            sm = next(r for r in snap if r["cohort"] == "Smart Money")
            self.assertEqual((sm["wallets"], sm["positioned"], sm["long_usd"]), (5, 5, 50_000))   # on the record only
            self.assertEqual(st.focus_size(), 5)
            self.assertEqual(len(st.due(c.t + 1)), 0)                              # nobody due right after a reading
            self.assertEqual(len(st.due(c.t + 11 * 60)), 0)
            due = st.db.execute("SELECT next_poll_at FROM wallets WHERE focus = 1").fetchall()
            self.assertTrue(all(86400 - 75 * 60 <= t <= 86400 - 5 * 60 for t, in due))    # the record: before 00:00 UTC
            self.assertEqual(len(st.due(c.t + 31 * 3600)), 10)                      # the rest at their daily check
            self.assertEqual(st.runs(1)[0]["status"], "done")
            self.assertGreaterEqual(sum(r["rate_limited"] for r in st.runs(5)), 1)


if __name__ == "__main__":
    unittest.main()


class DailyRecordTests(unittest.TestCase):
    def test_one_snapshot_a_day_with_the_record_s_groups_and_coins(self):
        from cohorts.assign import RECORD
        with tempfile.TemporaryDirectory() as d:
            st = Store(os.path.join(d, "c.db"))
            st.update_registry([("0xa1", 50_000.0, 2e6)], now=0)
            clk = Clock(86400 * 1000 + 100.0)
            sw = Sweeper(st, FakeSource(), TokenBucket(6000, clock=clk, sleep=clk.sleep), clock=clk, sleep=clk.sleep,
                         respect_quiet=False)
            stamps = []
            for step in (0, 1800, 20 * 3600, 5 * 3600):          # three ticks in one day, then the next day
                clk.t += step
                st.db.execute("UPDATE wallets SET next_poll_at = 0")
                st.db.commit()                     # the sweep writes from its own thread and connection
                asyncio.run(sw.run_once())
                stamps.append(st.latest_ts())
            self.assertEqual(len(set(stamps[:3])), 1)
            self.assertEqual(stamps[3] // 86400, 1001)
            rows = st.snapshot(stamps[3])
            self.assertTrue(all((r["dimension"], r["cohort"]) in RECORD for r in rows))
            self.assertEqual(sorted(r["symbol"] or "" for r in rows), ["", "BTC"])

    def test_the_registry_holds_the_record_and_the_roster_candidates(self):
        import cohorts.sweeper as mod
        from types import SimpleNamespace as W
        from unittest import mock
        ws = [W(address=a, account_value=v, all_time_pnl=p) for a, v, p in (
            ("0xproven", 12_000, 150_000), ("0xwhale", 2e6, -5e6), ("0xsmall", 90_000, 20_000),
            ("0xloser", 400_000, -2e6), ("0xcandidate", 15_000, 12_000))]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mod, "_store", Store(os.path.join(d, "c.db"))):
            self.assertEqual(mod.registry_from_leaderboard(ws, ["0xcandidate"], now=1), 3)
            self.assertEqual({r[0] for r in mod._store.due(2)}, {"0xproven", "0xwhale", "0xcandidate"})


class SameRosterTests(unittest.TestCase):
    """HyperLens's lists feed the signals' tracked-wallet check: reading the large accounts once a day instead
    of every 10 minutes to 2 hours gives the same lists."""

    def test_lists_match_those_built_from_frequent_readings(self):
        import random
        import cohorts.sweeper as mod
        import hl_intelligence as hl
        from unittest import mock
        rng = random.Random(7)
        now = 1_000_000_000.0
        ws = []
        for i in range(1500):
            av = 10 ** rng.uniform(4, 7.5)
            pnl = av * rng.uniform(-0.2, 0.9)
            ws.append(hl.TrackedWallet(address=f"0x{i:04d}", account_value=av, pnl=pnl, roi=rng.uniform(-20, 200),
                                       all_time_pnl=pnl + 10 ** rng.uniform(3, 7)))
        yesterday = {w.address: w.account_value * rng.choice([0, 0.001, 0.3, 1]) for w in ws}
        today = {a: (rng.choice([0, 1000, eq, 5e5]) if rng.random() < 0.3 else eq) for a, eq in yesterday.items()}
        held = {w.address: 9e4 for w in rng.sample(ws, 40)}         # once tracked: their highest reading in 7 days
        pnl = {w.address: w.all_time_pnl for w in ws}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mod, "_store", Store(os.path.join(d, "c.db"))), \
                mock.patch.object(hl, "_db_max_account_values", lambda since: held):
            st = mod._store
            candidates = hl.roster_candidates(ws)
            mod.registry_from_leaderboard(ws, [w.address for w in candidates], now=now)
            st.save_states([(w.address, now - 20 * 3600, yesterday[w.address], [], True, now) for w in ws])
            reads = []

            async def fetch_as(self, address, consumer):
                reads.append(address)
                return today[address], []
            # Before: a large account (in_focus at its last reading) was at most 2.5 hours old, the others a day old.
            before = {a: (today[a] if in_focus(eq, pnl[a]) else eq) for a, eq in yesterday.items()}
            stale = dict(yesterday)
            for known in (before, stale):
                known.update({a: max(known[a], v) for a, v in held.items()})
            want, naive = hl.build_cohorts(ws, before), hl.build_cohorts(ws, stale)
            with mock.patch.object(mod.ApiSource, "fetch_as", fetch_as), mock.patch.object(mod.time, "time", lambda: now):
                changed = asyncio.run(hl._confirm_roster(candidates, stale))
            got = hl.build_cohorts(candidates, stale)
        key = lambda x: ([w.address for w in x[0]], [w.address for w in x[1]], x[2])
        self.assertNotEqual(key(naive), key(want))                  # the day-old readings alone would not do
        self.assertTrue(changed)
        self.assertEqual(key(got), key(want))
        self.assertEqual(len(reads), len(set(reads)))
        self.assertLess(len(reads), len(candidates))

    def test_candidates_give_the_same_lists_as_the_whole_leaderboard(self):
        import random
        import hl_intelligence as hl
        rng = random.Random(3)
        ws = [hl.TrackedWallet(address=f"0x{i}", account_value=10 ** rng.uniform(3, 7.5), pnl=10 ** rng.uniform(2, 6),
                               roi=rng.choice([None, rng.uniform(0, 300)]), all_time_pnl=10 ** rng.uniform(2, 7)) for i in range(3000)]
        perp = {w.address: w.account_value * rng.random() for w in ws if rng.random() < 0.8}
        self.assertEqual(hl.build_cohorts(ws, perp), hl.build_cohorts(hl.roster_candidates(ws), perp))


class RetryTests(unittest.TestCase):
    def test_failed_wallet_is_retried_once(self):
        class Flaky(FakeSource):
            def __init__(self):
                super().__init__()
                self.fails = {"0xa1": 1, "0xb1": 5}
            async def fetch(self, address):
                if self.fails.get(address, 0) > 0:
                    self.fails[address] -= 1
                    return None
                return await super().fetch(address)
        with tempfile.TemporaryDirectory() as d:
            st = Store(os.path.join(d, "c.db"))
            st.update_registry([("0xa1", 50_000.0, 2e5), ("0xb1", 50_000.0, 2e5)], now=0)
            c = Clock(100.0)
            asyncio.run(Sweeper(st, Flaky(), TokenBucket(6000, clock=c, sleep=c.sleep), clock=c, sleep=c.sleep,
                                respect_quiet=False).run_once())
            run = st.runs(1)[0]
            self.assertEqual((run["polled"], run["errors"], run["weight"]), (1, 1, 8))   # a1 recovered, b1 gave up


class HyperLensFeedTests(unittest.TestCase):
    def test_newly_pinned_wallets_are_due_and_old_db_migrates(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "old.db")
            old = sqlite3.connect(path)
            old.execute("CREATE TABLE wallets (address TEXT PRIMARY KEY, first_seen REAL NOT NULL, last_seen REAL NOT NULL, "
                        "lb_value REAL, all_time_pnl REAL, active INTEGER NOT NULL DEFAULT 1, focus INTEGER NOT NULL DEFAULT 0, "
                        "next_poll_at REAL NOT NULL DEFAULT 0)")
            old.commit()
            old.close()
            st = Store(path)                                                      # adds the pinned column
            st.update_registry([("0xa", 20_000.0, 0.0), ("0xb", 20_000.0, 0.0)], now=0)
            st.db.execute("UPDATE wallets SET next_poll_at = 1e12")               # both checked recently
            self.assertEqual(st.due(1000.0), [])
            self.assertEqual(st.set_pinned(["0xB"]), 1)
            self.assertEqual([r[0] for r in st.due(1000.0)], ["0xb"])              # newly pinned: due at once
            self.assertEqual(st.due(1000.0)[0][2:], (1, 4))                          # pinned, settled streak

    def test_sweep_responses_feed_hyperlens_roster(self):
        import hl_intelligence as hl
        from unittest import mock
        roster = [hl.TrackedWallet(address="0xroster", account_value=1e6)]
        data = {"marginSummary": {"accountValue": "250000"}, "assetPositions": [
            {"position": {"coin": "ETH", "szi": "10", "entryPx": "2000", "positionValue": "21000", "leverage": {"type": "cross", "value": 3}}}]}
        with mock.patch.object(hl, "_roster", roster), mock.patch.object(hl, "_snapshots", {}), \
                mock.patch.object(hl, "_consensus", {}), mock.patch.object(hl, "_last_db_save_at", 1e18):
            self.assertFalse(hl.ingest_state("0xstranger", data))
            self.assertTrue(hl.ingest_state("0xROSTER", data))
            hl.after_ingest()
            self.assertEqual(roster[0].account_value, 250_000)
            self.assertEqual(hl._consensus["ETH"].long_count, 1)

    def test_hyperlens_skips_roster_poll_when_the_sweep_feeds_it(self):
        import hl_intelligence as hl
        from unittest import mock
        roster = [hl.TrackedWallet(address=f"0x{i}", account_value=1e6) for i in range(3)]
        fetch = mock.AsyncMock(return_value=None)
        with mock.patch.object(hl, "_roster", roster), mock.patch.object(hl, "_asset_index_map", {"x": "y"}), \
                mock.patch.object(hl, "_poll_plan", {}), mock.patch.object(hl, "_fetch_wallet_positions", fetch), \
                mock.patch.object(hl, "_get_watchlist_addresses", return_value={"0x1"}), \
                mock.patch.object(hl, "roster_via_cohorts", return_value=True):
            asyncio.run(hl.poll_positions())
        self.assertEqual([c.args[2].address for c in fetch.call_args_list], ["0x1"])     # followed wallet only
