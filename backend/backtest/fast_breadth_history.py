"""
Seed for the Market page's 4H line (backend/seeds/fast_breadth_seed.json): the share of the page's own coins in
Uptrend or Overheated on 4H at each daily close, by the live engine, and the past cases of the market turns study
(docs/reviews/market-turns-study.md, sign 1 up) with what followed.

  python -m backtest.fast_breadth_history build     (from backend/; needs `python -m research.market_turns_data candles`
                                                     and `python -m research.market_turns build` first; about 15 minutes)
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from market_history import SEED_PATH, fast_rows
from research import market_turns as mt
from research.market_turns_data import CACHE

OUT = Path(__file__).resolve().parent.parent / "seeds" / "fast_breadth_seed.json"
FIRST = 18748                                    # 1 May 2021, the page's first day


def _one(job):
    pair, window, min_bars = job
    f = CACHE / "k4h" / f"{pair}.npy"
    if not f.exists():
        return pair, {}
    out = {}
    for s in mt.segments(np.load(f)):
        days = [int(d) for i, d in enumerate(mt.daily(s)["day"]) if d >= FIRST and i + 1 >= min_bars]
        out.update(fast_rows([[r[0] * 1000, *r[1:6]] for r in s], days, window))
    return pair, out


def build() -> None:
    seed = json.loads(SEED_PATH.read_text())
    per: dict = {}
    t0 = time.time()
    with ProcessPoolExecutor(4) as ex:
        for k, (pair, r) in enumerate(ex.map(_one, [(p, seed["window"], seed["min_bars"]) for p in seed["pairs"]])):
            for d, up in r.items():
                per.setdefault(d, []).append(up)
            if k % 25 == 0:
                print(k, "of", len(seed["pairs"]), round(time.time() - t0), "s", flush=True)
    rows = [[d, len(v), round(sum(v) / len(v), 4)] for d, v in sorted(per.items()) if len(v) >= seed["min_coins"]]
    m = mt.market()
    cases = []
    for t in m.events(m.gap_up):
        o = m.change(t, 30)
        cases.append([t, round(m.by[t]["fast"], 3), round(m.by[t]["slow"], 3), *([round(100 * x, 1) for x in o] if o else [None, None])])
    OUT.write_text(json.dumps({"version": 1, "columns": ["day", "coins", "share"], "rows": rows,
                               "rule": {"fast": mt.FAST_HI, "slow": mt.SLOW_LO, "apart": mt.APART, "days": 30},
                               "case_columns": ["day", "fast", "slow", "alt30", "btc30"], "cases": cases}, separators=(",", ":")))
    print(len(rows), "days,", len(cases), "cases ->", OUT.name, flush=True)


if __name__ == "__main__":
    build()
