"""
Did coins stretched above the typical coin do better or worse, by market stage?
(docs/reviews/above-typical-study.md, declared before any return)

  python -m research.above_typical fetch            daily candles, listed and delisted (about 2 minutes, resumable)
  python -m research.above_typical shape            stages and counts only: no return is read
  python -m research.above_typical run --out JSON
"""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from engines.rcce_engine import _calc_zscore_hybrid
from research.market_turns import segments
from research.market_turns_data import API, CACHE, Pace, get, pairs
from research.negative_funding import ts

DAY = 86400
START, LAST, SPLIT = ts("2018-01-01") // DAY, ts("2026-12-31") // DAY, ts("2023-01-01") // DAY
TOP, MIN_COINS, MIN_BARS = 100, 30, 200
TURN, EVERY, H, FIFTH = 0.75, 10, 30, 0.2
MIN_N, MIN_HALF, EDGE, BAR_P, BOOT = 8, 3, 0.03, 0.0125, 10_000
STAGES = ("rally building", "rally fading", "selling off", "selling easing")


def fetch() -> None:
    d = CACHE / "k1d"
    d.mkdir(parents=True, exist_ok=True)
    names, pace = pairs(), Pace(30)
    todo = [n for n in names if not (d / f"{n}.npy").exists()]
    print(len(names), "pairs,", len(todo), "to read", flush=True)

    def one(n):
        rows, t = [], START * DAY * 1000
        while True:
            pace.wait()
            got = json.loads(get(f"{API}/klines?symbol={n}&interval=1d&startTime={t}&endTime={(LAST + 1) * DAY * 1000 - 1}&limit=1000") or b"[]")
            rows += [[r[0] // 1000, float(r[4]), float(r[7])] for r in got]
            if len(got) < 1000:
                break
            t = got[-1][0] + DAY * 1000
        np.save(d / f"{n}.npy", np.array(rows, float).reshape(-1, 3))
    with ThreadPoolExecutor(24) as ex:
        list(ex.map(one, todo))
    print("done", flush=True)


class Market:
    """Coins as rows, days as columns from START: closes (the last one kept after a coin stops), scores, membership."""

    def __init__(self, coins: dict):
        n = LAST - START + 1
        self.names = sorted(coins)
        self.close, self.z = np.full((len(coins), n), np.nan), np.full((len(coins), n), np.nan)
        usd = np.full((len(coins), n), np.nan)
        for k, name in enumerate(self.names):
            a = coins[name]
            d = (a[:, 0] // DAY).astype(int) - START
            z = _calc_zscore_hybrid(a[:, 1], 200, 300)
            z[:MIN_BARS - 1] = np.nan
            self.close[k, d], self.z[k, d] = a[:, 1], z
            v = np.concatenate([[0.0], np.cumsum(a[:, 2])])
            i = np.arange(len(a))
            usd[k, d] = v[i + 1] - v[np.maximum(i - 29, 0)]
            for g in np.flatnonzero(np.diff(d) > 1):                     # a short gap keeps the price before it
                self.close[k, d[g] + 1:d[g + 1]] = a[g, 1]
            self.close[k, d[-1] + 1:] = a[-1, 1]
        usd[~np.isfinite(self.z)] = np.nan
        rank = np.argsort(np.argsort(-np.nan_to_num(usd, nan=-1), axis=0), axis=0)
        self.member = np.isfinite(usd) & (rank < TOP)
        self.ok = self.member.sum(0) >= MIN_COINS
        self.median = np.array([np.median(self.z[self.member[:, t], t]) if self.ok[t] else np.nan for t in range(n)])
        self.btc = np.array([x.split("#")[0] == "BTCUSDT" for x in self.names])


def stages(median: np.ndarray) -> np.ndarray:
    """-1 before the first reading, else 0-3 (STAGES); only the past is used."""
    out, way, far = np.full(len(median), -1), 0, None
    for t, v in enumerate(median):
        if not np.isfinite(v):
            continue
        if far is None:
            far, lo, hi = v, v, v
        if way == 0:                                                     # until the first 0.75 move
            lo, hi = min(lo, v), max(hi, v)
            way = 1 if v - lo >= TURN else -1 if hi - v >= TURN else 0
            far = v
            if way == 0:
                continue
        far = max(far, v) if way > 0 else min(far, v)
        if way * (far - v) >= TURN:
            way, far = -way, v
        out[t] = (0 if way > 0 else 1) if v >= 0 else (2 if way < 0 else 3)
    return out


def episodes(stage: np.ndarray) -> list:
    """[(stage, first day, last day)]"""
    out = []
    for t, s in enumerate(stage):
        if s < 0:
            continue
        if out and out[-1][0] == s and out[-1][2] == t - 1:
            out[-1][2] = t
        else:
            out.append([int(s), t, t])
    return [tuple(x) for x in out]


def groups(m: Market, t: int) -> dict:
    """Row numbers of the day's highest fifth, lowest fifth and upper half by score, without BTC; and of the market."""
    k = np.flatnonzero(m.member[:, t])
    c = k[~m.btc[k]]
    c = c[np.argsort(-m.z[c, t], kind="stable")]
    q = max(1, round(FIFTH * len(c)))
    return {"above": c[:q], "below": c[-q:], "upper half": c[:len(c) // 2], "market": k}


def change(m: Market, rows, t: int, e: int) -> np.ndarray:
    return m.close[rows, e] / m.close[rows, t] - 1


def results(m: Market, eps: list, group: str, end: bool = False, avg=np.median) -> dict:
    """{stage: [(first day, mean result)]} over episodes; to the episode's end if `end`, else over H days."""
    out: dict = {s: [] for s in range(4)}
    for s, a, b in eps:
        r = []
        for t in range(a, b + 1, EVERY):
            e = b if end else t + H
            if e >= m.close.shape[1] or e <= t:
                continue
            g = groups(m, t)
            r.append(float(avg(change(m, g[group], t, e)) - avg(change(m, g["market"], t, e))))
        if r:
            out[s].append((a, float(np.mean(r))))
    return out


def judge(r: list, seed: int = 3) -> dict:
    if not r:
        return {"n": 0, "met": False}
    first, v = np.array([a + START < SPLIT for a, _ in r]), np.array([x for _, x in r])
    b = v[np.random.default_rng(seed).integers(0, len(v), (BOOT, len(v)))].mean(1)
    p = min(1.0, 2 * (min((b <= 0).sum(), (b >= 0).sum()) + 1) / (BOOT + 1))
    half = [float(v[w].mean()) if w.any() else None for w in (first, ~first)]
    way = 1 if v.mean() > 0 else -1
    cond = {"enough": len(v) >= MIN_N and min(first.sum(), (~first).sum()) >= MIN_HALF, "edge": bool(abs(v.mean()) >= EDGE),
            "chance": p <= BAR_P, "halves": all(x is not None and way * x > 0 for x in half)}
    return {"n": len(v), "halves_n": [int(first.sum()), int((~first).sum())], "mean": float(v.mean()), "median": float(np.median(v)),
            "better": int((v > 0).sum()), "p": float(p), "halves": half, "conditions": {k: bool(x) for k, x in cond.items()}, "met": bool(all(cond.values()))}


def market() -> Market:
    coins = {}
    for f in sorted((CACHE / "k1d").glob("*.npy")):
        for k, s in enumerate(segments(np.load(f))):
            if len(s) > MIN_BARS:
                coins[f"{f.stem}#{k}"] = s
    return Market(coins)


def iso(t: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime((t + START) * DAY))


def shape() -> None:
    m = market()
    eps = episodes(stages(m.median))
    ok = np.flatnonzero(m.ok)
    print(len(m.names), "coins,", iso(ok[0]), iso(ok[-1]), len(ok), "days, coins a day", int(m.member.sum(0)[ok].min()), "to", int(m.member.sum(0)[ok].max()))
    for s, n in enumerate(STAGES):
        e = [x for x in eps if x[0] == s]
        print(n, len(e), "episodes, before 2023:", sum(a + START < SPLIT for _, a, _ in e), "days", sum(b - a + 1 for _, a, b in e), "median length", np.median([b - a + 1 for _, a, b in e]))
    print("latest", [(STAGES[s], iso(a), iso(b)) for s, a, b in eps[-4:]], round(float(m.median[-1]), 2))


def run(out: str) -> None:
    m = market()
    st = stages(m.median)
    eps = episodes(st)
    res: dict = {"tests": {}, "context": {}, "stay": {}}
    for name, kw in (("above", {}), ("below", {}), ("upper half", {}), ("above, to the stage's end", {"end": True}), ("below, to the stage's end", {"end": True}),
                     ("above, averages", {"avg": np.mean}), ("below, averages", {"avg": np.mean})):
        r = results(m, eps, name.split(",")[0], **kw)
        (res["tests"] if name == "above" else res["context"].setdefault(name, {})).update({STAGES[s]: judge(x) for s, x in r.items()})
    res["episodes"] = {STAGES[s]: [(iso(a), round(x, 4)) for a, x in v] for s, v in results(m, eps, "above").items()}
    for s in range(4):
        k = [float(np.mean(np.isin(groups(m, t)["above"], groups(m, t + H)["upper half"]))) for q, a, b in eps if q == s for t in range(a, b + 1, EVERY)
             if t + H < m.z.shape[1]]
        res["stay"][STAGES[s]] = float(np.mean(k))
    k, t = next(i for i, n in enumerate(m.names) if n.startswith("STRKUSDT")), m.z.shape[1] - 1
    c = np.flatnonzero(m.member[:, t] & ~m.btc)
    own = [(iso(u), round(float(m.z[k, u]), 2), round(float(change(m, [k], u, u + H)[0]), 3), round(float(np.median(change(m, groups(m, u)["market"], u, u + H))), 3))
           for q, a, b in eps if q == st[t] for u in range(a, b + 1, EVERY) if u + H <= t and m.member[k, u] and k in groups(m, u)["above"]]
    res["starknet"] = {"score": float(m.z[k, t]), "typical": float(m.median[t]), "in_market": bool(m.member[k, t]), "higher_than": float(np.mean(m.z[c, t] < m.z[k, t])),
                       "in_above": bool(k in groups(m, t)["above"]), "stage": STAGES[st[t]], "earlier": own}
    res["above_today"] = [(m.names[i].split("#")[0][:-4], round(float(m.z[i, t]), 2)) for i in groups(m, t)["above"]]
    Path(out).write_text(json.dumps(res))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=("fetch", "shape", "run"))
    p.add_argument("--out")
    a = p.parse_args()
    {"fetch": fetch, "shape": shape, "run": lambda: run(a.out)}[a.cmd]()
