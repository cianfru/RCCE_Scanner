"""The minute-by-minute pass over every market lets the event loop answer requests between markets."""
import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import decision_pipeline as dp
import scanner


class PassYields(unittest.TestCase):
    def test_other_work_runs_while_markets_are_decided(self):
        rows = [{"symbol": f"C{i}/USDT", "timeframe": "4h", "regime": "FLAT", "signal": "WAIT"} for i in range(80)]
        state = types.SimpleNamespace(results={}, anomaly_hot_symbols=set())
        decided, seen = [], []

        def decide(row, *a, **k):
            decided.append(row["symbol"])

        async def go():
            async def other():
                while len(decided) < len(rows):
                    seen.append(len(decided))
                    await asyncio.sleep(0)
            task = asyncio.create_task(other())
            await scanner._synthesize_and_enrich(rows, "4h", {}, None, None, None, None, {}, state)
            await task

        with mock.patch.object(scanner, "evaluate_decision", decide), \
                mock.patch.object(scanner, "_compute_priority", lambda r: 0), \
                mock.patch.object(scanner, "compute_alt_season_gauge", lambda *a: {}):
            asyncio.run(go())
        self.assertEqual(decided, [r["symbol"] for r in rows])
        self.assertGreaterEqual(len(set(seen)), 80 // scanner._YIELD_EVERY - 1)

    def test_a_markets_recorded_state_holds_its_own_entries_only(self):
        state = dp.new_state()
        state.signal_first_seen_at = {"A/USDT:4h": 1, "B/USDT:4h": 2}
        state.oi_history = {("A/USDT", "4h"): [1, 2], ("A/USDT", "1d"): [3]}
        got = dp.capture_state(state, "A/USDT", "4h")
        self.assertEqual(got["signal_first_seen_at"], [["A/USDT:4h", 1]])
        self.assertEqual(got["oi_history"], [[["A/USDT", "4h"], [1, 2]]])
        self.assertEqual(got["vpin_history"], [])
        got["oi_history"][0][1].append(9)
        self.assertEqual(state.oi_history[("A/USDT", "4h")], [1, 2])


if __name__ == "__main__":
    unittest.main()
