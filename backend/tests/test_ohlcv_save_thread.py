"""The price store is written to disk from a thread: the event loop keeps answering while a slow volume takes the file."""
import asyncio
import pickle
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import data_fetcher as df


def bars(n, close=1.0):
    step = 14_400_000
    t = (time.time() * 1000 // step - n + 1 + np.arange(n, dtype=float)) * step      # ends at the open bar
    return {f: (t if f == "timestamp" else np.full(n, close)) for f in df._FIELDS}


class SaveInThread(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "ohlcv.pkl"
        self.store = df.OHLCVStore()
        self.store.update("SOL/USDT", "4h", bars(250))

    def tearDown(self):
        self.dir.cleanup()

    def test_loop_runs_on_and_the_file_holds_the_moment_of_the_save(self):
        real = pickle.dump

        def slow(body, f, protocol=None):
            time.sleep(0.4)
            real(body, f, protocol=protocol)

        async def go():
            longest, last, stop = 0.0, time.monotonic(), False

            async def beat():
                nonlocal longest, last
                while not stop:
                    await asyncio.sleep(0.01)
                    longest, last = max(longest, time.monotonic() - last), time.monotonic()
            b = asyncio.create_task(beat())
            save = asyncio.create_task(self.store.save_in_thread(self.path))
            await asyncio.sleep(0.1)
            self.store.update("ETH/USDT", "4h", bars(250, 2.0))      # arrives while the file is being written
            self.store.update("SOL/USDT", "4h", bars(250, 9.0))
            ok = await save
            stop = True
            await b
            return ok, longest

        with mock.patch.object(df.pickle, "dump", slow):
            ok, longest = asyncio.run(go())
        self.assertTrue(ok)
        self.assertLess(longest, 0.3)
        body = pickle.loads(self.path.read_bytes())
        self.assertEqual(list(body["store"]), ["SOL/USDT|4h"])
        self.assertEqual(body["store"]["SOL/USDT|4h"]["close"][-1], 1.0)
        again = df.OHLCVStore()
        self.assertTrue(again.load_from_disk(self.path))

    def test_debounce_force_and_retry_after_a_failure(self):
        self.assertTrue(self.store.save_to_disk(self.path))
        self.assertFalse(asyncio.run(self.store.save_in_thread(self.path)))
        self.assertTrue(self.store.save_to_disk(self.path, force=True))
        with mock.patch.object(df.pickle, "dump", side_effect=OSError("full")):
            self.assertFalse(self.store.save_to_disk(self.path, force=True))
        self.assertTrue(asyncio.run(self.store.save_in_thread(self.path)))


if __name__ == "__main__":
    unittest.main()
