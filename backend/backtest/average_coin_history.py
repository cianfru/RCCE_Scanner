"""
Seed for the average coin (backend/seeds/average_coin_seed.json): its daily log moves since July 2020, by the same rule as
the live ones (market_stretch.daily_moves), on the market history's coins.

  python -m backtest.average_coin_history        (from backend/; about a minute)
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import market_stretch as ms
from market_history import DAY_MS, SEED_PATH
from research.market_turns_data import API, get

FIRST = 18444                      # 1 July 2020: 300 days before the market history's first day


def closes(pair: str) -> dict:
    out, t = {}, (FIRST - 400) * DAY_MS
    while True:
        got = json.loads(get(f"{API}/klines?symbol={pair}&interval=1d&startTime={t}&limit=1000") or b"[]")
        out.update({int(r[0]) // DAY_MS: float(r[4]) for r in got})
        if len(got) < 1000:
            return out
        t = got[-1][0] + DAY_MS


def main() -> None:
    from engines.rcce_engine import _calc_zscore_hybrid
    pairs = json.loads(SEED_PATH.read_text())["pairs"]
    last = int(time.time()) // 86400 - 1
    n = last - FIRST + 2
    with ThreadPoolExecutor(12) as ex:
        got = list(ex.map(closes, pairs))
    price, has = [], []
    for d in got:
        days = sorted(x for x in d if x <= last)
        cut = max((i for i in range(1, len(days)) if days[i] - days[i - 1] > 5), default=0)
        days = days[cut:]
        if len(days) < ms.MIN_BARS:
            continue
        logp = np.log(np.array([d[x] for x in days]))
        z = _calc_zscore_hybrid(np.exp(logp), 200, ms.LINE)
        z[:ms.MIN_BARS - 1] = np.nan
        price.append(ms._place(days, logp, last, n))
        has.append(np.isfinite(ms._place(days, z, last, n)))
    moves = ms.daily_moves(np.array(price), np.array(has))
    ms.SEED_PATH.write_text(json.dumps({"first": FIRST, "moves": [int(round(1e4 * x)) for x in moves]}, separators=(",", ":")))
    print(len(price), "coins,", len(moves), "days; coins on the first day", int(np.array(has)[:, 1].sum()))


if __name__ == "__main__":
    main()
