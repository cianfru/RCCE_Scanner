"""
Data for the market turns study (docs/reviews/market-turns-study.md): every Binance USDT spot pair, listed or
delisted, 4-hour candles; and Binance futures' open interest at each 00:00 UTC. No outcome is read here.

  python -m research.market_turns_data candles        (resumable)
  python -m research.market_turns_data oi             (resumable; needs `python -m research.market_turns build` first)
"""
from __future__ import annotations

import csv
import io
import json
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from research.negative_funding import ts

CACHE = Path(__file__).resolve().parent.parent / "data" / "market_turns_cache"
API = "https://data-api.binance.vision/api/v3"
METRICS = "https://data.binance.vision/data/futures/um/daily/metrics"
START, END, OI_START = ts("2018-06-01"), ts("2026-12-24"), ts("2020-09-01")
BAR = 14400
# Not coins that trade on their own: dollars and other currencies, gold, wrapped or staked copies.
SKIP = {"USDC", "BUSD", "TUSD", "PAX", "USDP", "USDS", "USDSB", "SUSD", "DAI", "FDUSD", "UST", "USTC", "USD1", "USDE", "XUSD", "BFUSD",
        "RLUSD", "EUR", "EURI", "AEUR", "GBP", "AUD", "TRY", "BRL", "RUB", "UAH", "NGN", "BIDR", "BVND", "BKRW", "IDRT", "ZAR",
        "PAXG", "XAUT", "WBTC", "WBETH", "BNSOL", "BETH", "USDSOLD", "U", "KGST"}


TLS = ssl.create_default_context()                       # one for all requests: building it is the costly part


def get(url: str, tries: int = 6):
    for k in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=40, context=TLS) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                return None
            time.sleep(min(60, 5 * 2 ** k) if e.code in (418, 429) else 1 + k)
        except Exception:
            time.sleep(1 + k)
    raise RuntimeError(url)


def pairs() -> list:
    s = json.loads(get(f"{API}/exchangeInfo"))["symbols"]
    return sorted(x["symbol"] for x in s if x["quoteAsset"] == "USDT" and x["baseAsset"] not in SKIP and x["baseAsset"].isascii()
                  and not re.search(r"(UP|DOWN|BULL|BEAR)$", x["baseAsset"]) or x["symbol"] in ("JUPUSDT", "SYRUPUSDT"))


class Pace:
    """At most `rate` requests a second over all threads."""

    def __init__(self, rate: float):
        self.step, self.next, self.lock = 1 / rate, 0.0, threading.Lock()

    def wait(self):
        with self.lock:
            self.next = max(self.next, time.time()) + self.step
            d = self.next - time.time()
        if d > 0:
            time.sleep(d)


def candles() -> None:
    d = CACHE / "k4h"
    d.mkdir(parents=True, exist_ok=True)
    names, pace = pairs(), Pace(35)
    (CACHE / "pairs.json").write_text(json.dumps(names))
    todo = [n for n in names if not (d / f"{n}.npy").exists()]
    print(len(names), "pairs,", len(todo), "to read", flush=True)

    def one(n):
        rows, t = [], START * 1000
        while t < END * 1000:
            pace.wait()
            got = json.loads(get(f"{API}/klines?symbol={n}&interval=4h&startTime={t}&endTime={END * 1000 - 1}&limit=1000") or b"[]")
            if not got:
                break
            rows += [[r[0] // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]), float(r[7])] for r in got]
            t = got[-1][0] + BAR * 1000
            if len(got) < 1000:
                break
        np.save(d / f"{n}.npy", np.array(rows, float).reshape(-1, 7))
    with ThreadPoolExecutor(16) as ex:
        list(ex.map(one, todo))
    print("done", flush=True)


def oi() -> None:
    """Open interest (coins) and its dollar value at 00:00 UTC, for each coin on the days it is needed."""
    need = json.loads((CACHE / "oi_need.json").read_text())                          # {pair: [day, ...]}
    d = CACHE / "oi"
    d.mkdir(parents=True, exist_ok=True)

    def day_of(job):
        n, day = job
        iso = time.strftime("%Y-%m-%d", time.gmtime(day * 86400))
        raw = get(f"{METRICS}/{n}/{n}-metrics-{iso}.zip")
        if raw is None:
            return n, day, None
        try:
            z = zipfile.ZipFile(io.BytesIO(raw))
            rows = list(csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]))))
            r = min(rows, key=lambda x: x["create_time"])
            late = r["create_time"][11:13] > "03"
            return n, day, None if late else [float(r["sum_open_interest"]), float(r["sum_open_interest_value"])]
        except Exception:
            return n, day, None
    for n, days in sorted(need.items(), key=lambda kv: -len(kv[1])):
        f = d / f"{n}.json"
        have = json.loads(f.read_text()) if f.exists() else {}
        todo = [(n, x) for x in days if str(x) not in have]
        if not todo:
            continue
        with ThreadPoolExecutor(32) as ex:
            for _, day, v in ex.map(day_of, todo):
                have[str(day)] = v
        f.write_text(json.dumps(have))
        print(n, len(have), sum(v is not None for v in have.values()), flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    {"candles": candles, "oi": oi}[sys.argv[1]]()
