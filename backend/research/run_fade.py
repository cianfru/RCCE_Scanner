"""
Did shorting a coin after a 50% day pay? (docs/reviews/run-fade-study.md, declared before any outcome)

Run from backend/:
  python -m research.run_fade fetch                    older Binance candles (resumable)
  python -m research.run_fade fund --venue V           funding, only for coins with runs (resumable)
  python -m research.run_fade counts --venue V         runs only: no outcome is read
  python -m research.run_fade run --venue V --out JSON

V: bn_old, bn, hl. Nothing here runs on the production server.
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote

import numpy as np

from research import shock_reversal as sr
from research.negative_funding import Gate, _csv_rows, _get, bn_symbols, ts

HOUR, DAY = 3600, 86400
RUN, DROP, WAIT = 0.50, 0.20, 7 * DAY
HISTORY, APART, TAIL = 192 * HOUR, 37 * DAY, 37 * DAY
LIQUID, FLOOR = 1_000_000, 25_000
COST = {"liquid": 0.004, "thin": 0.015}
HOLDS, SHOWN, STOPS = (7, 30), (1, 7, 30), (0.30, 0.50)
MIN_TRADES, BAR_P, BOOT = 40, 0.01, 10_000
SKIP = {"SKR", "NOT", "SKRUSDT", "NOTUSDT"}
WINDOW = {**sr.WINDOW, "bn_old": (ts("2022-12-01"), ts("2024-12-01"))}
OLD = ["2022-12"] + [f"{y}-{m:02d}" for y in (2023, 2024) for m in range(1, 13) if (y, m) <= (2024, 11)]


class Coin:
    """Candles [(open time, o, h, l, c, quote volume)] without gaps over a day; prints [(time, rate, ...)]."""

    def __init__(self, candles, prints=()):
        a = np.array(candles, float).reshape(-1, 6)
        self.t, self.o, self.h, self.c = a[:, 0].astype(np.int64), a[:, 1], a[:, 2], a[:, 4]
        self.vol = np.concatenate([[0.0], np.cumsum(a[:, 5])])
        p = np.array([x[:2] for x in prints], float).reshape(-1, 2)
        p = p[np.argsort(p[:, 0], kind="stable")]
        self.ft = p[:, 0].astype(np.int64)
        at = np.clip(np.searchsorted(self.t, self.ft, "right") - 1, 0, None)
        self.paid = np.concatenate([[0.0], np.cumsum(p[:, 1] * self.o[at])])      # per unit of the coin
        # The rise over 24 hours, and dollars a day in the week before those 24 hours.
        ref = np.searchsorted(self.t, self.t - DAY, "right") - 1
        old = self.t - self.t[0] >= HISTORY
        self.rise = np.where(old & (ref >= 0), self.c / self.c[np.maximum(ref, 0)] - 1, np.nan)
        b, e = np.searchsorted(self.t, self.t + HOUR - 8 * DAY), np.searchsorted(self.t, self.t + HOUR - DAY)
        self.daily = np.where(old, (self.vol[e] - self.vol[b]) / 7, 0.0)

    def group(self, i: int) -> Optional[str]:
        v = self.daily[i]
        return "liquid" if v >= LIQUID else "thin" if v >= FLOOR else None


def split(candles) -> List[list]:
    out, last = [], None
    for x in sorted(candles):
        if last is None or x[0] - last > DAY:
            out.append([])
        out[-1].append(x)
        last = x[0]
    return out


def runs(k: Coin, end: int) -> List[int]:
    out, last = [], None
    for i in np.flatnonzero(k.rise >= RUN - 1e-12):
        t = k.t[i]
        if k.group(i) and i + 1 < len(k.t) and t + HOUR + TAIL <= end and (last is None or t - last >= APART):
            out.append(int(i))
            last = t
    return out


def after_drop(k: Coin, i: int) -> Optional[int]:
    """The entry candle after the first close 20% below the high since the run's 24 hours began."""
    a = np.searchsorted(k.t, k.t[i] - DAY, "right")
    high = k.h[a:i + 1].max()
    for j in range(i, len(k.t) - 1):
        if k.t[j] - k.t[i] > WAIT:
            return None
        high = max(high, k.h[j])
        if k.c[j] <= high * (1 - DROP) + 1e-12:
            return j + 1
    return None


def short(k: Coin, i: int, days: int, cost: float, stop: Optional[float] = None) -> dict:
    """Short 1x at candle i's open for `days`."""
    e, t0 = k.o[i], k.t[i]
    j = int(np.searchsorted(k.t, t0 + days * DAY))
    t, h = k.t[i:j], k.h[i:j]
    base = k.paid[np.searchsorted(k.ft, t0, "right")]
    got = (k.paid[np.searchsorted(k.ft, t, "right")] - base) / e                    # received so far; negative when paid
    dead = np.flatnonzero(1 - (h / e - 1) + got <= 0)
    out = np.flatnonzero(h / e - 1 >= stop) if stop is not None else np.array([], int)
    worst = float(h.max() / e - 1)
    if len(out) and (not len(dead) or out[0] <= dead[0]):
        q = int(out[0])
        net = 1 - max(k.o[i + q], e * (1 + stop)) / e + got[q] - cost
        return {"net": float(max(net, -1.0)), "worst": worst, "funding": float(got[q]), "liquidated": False}
    if len(dead):
        return {"net": -1.0, "worst": worst, "funding": float(got[dead[0]]), "liquidated": True}
    f = (k.paid[np.searchsorted(k.ft, t[-1] + HOUR, "right")] - base) / e
    return {"net": float(max(1 - k.c[j - 1] / e + f - cost, -1.0)), "worst": worst, "funding": float(f), "liquidated": False}


def ordinary(k: Coin, end: int) -> List[int]:
    hot = k.t[np.flatnonzero(k.rise >= RUN - 1e-12)]
    m = np.flatnonzero((k.t % DAY == 0) & (k.daily >= FLOOR) & (k.t + TAIL <= end))
    p = np.searchsorted(hot, k.t[m])                                              # hot hours before this open
    return [int(i) for i, q in zip(m, p) if q == 0 or k.t[i] - hot[q - 1] > 7 * DAY]


def coin(job) -> dict:
    """Every trade and comparison of one coin."""
    name, path, fpath, end = job
    prints = json.loads(Path(fpath).read_text())
    ev, comp = [], []
    parts = [Coin(s, prints) for s in split(json.loads(Path(path).read_text()))]
    for k in parts:
        for i in runs(k, end):
            g = k.group(i)
            week = slice(i + 1, int(np.searchsorted(k.t, k.t[i] + HOUR + 7 * DAY)))
            for entry, at in (("at once", i + 1), ("after a drop", after_drop(k, i))):
                if at is None:
                    continue
                x = {"coin": name, "group": g, "entry": entry, "run": int(k.t[i]), "t": int(k.t[at]), "rise": float(k.rise[i]),
                     "daily": float(k.daily[i]), "further": float(k.h[week].max() / k.c[i] - 1)}
                for d in SHOWN:
                    x[f"{d}d"] = short(k, at, d, COST[g])
                    if d in HOLDS:
                        for s in STOPS:
                            x[f"{d}d stop {s:.0%}"] = short(k, at, d, COST[g], s)
                ev.append(x)
    if ev:
        for k in parts:
            for i in ordinary(k, end):
                g = k.group(i)
                comp.append([g] + [short(k, i, d, COST[g])["net"] for d in HOLDS])
    return {"events": ev, "comparison": comp}


def boot_p(t, net, block: int, seed: int = 7) -> float:
    """One-sided: share of block-resampled means at or below 0."""
    _, g = np.unique(np.asarray(t) // block, return_inverse=True)
    n, s = np.bincount(g), np.bincount(g, weights=net)
    r = np.random.default_rng(seed).integers(0, len(n), (BOOT, len(n)))
    return float(((s[r].sum(1) <= 0).sum() + 1) / (BOOT + 1))


def stats(xs: List[dict]) -> dict:
    if not xs:
        return {"n": 0}
    v = np.array([x["net"] for x in xs])
    w = np.array([x["worst"] for x in xs])
    return {"n": len(v), "mean": float(v.mean()), "median": float(np.median(v)), "win": float((v > 0).mean()), "p10": float(np.quantile(v, .1)),
            "liquidated": sum(x["liquidated"] for x in xs), "median_against": float(np.median(w)), "against_50": float((w >= .5).mean()),
            "funding": float(np.mean([x["funding"] for x in xs]))}


def judge(t, net, comp, days: int) -> dict:
    n = len(net)
    out = {"n": n, "comparison": float(np.mean(comp)) if len(comp) else None}
    if n:
        out |= {"mean": float(np.mean(net)), "median": float(np.median(net))}
    if n < MIN_TRADES or not len(comp):
        return out | {"met": False, "reason": "too few trades"}
    p = boot_p(t, np.asarray(net), days * DAY)
    cond = {"mean": bool(out["mean"] > 0 and p <= BAR_P), "median": out["median"] > 0, "comparison": out["mean"] > out["comparison"]}
    return out | {"p": p, "conditions": cond, "met": all(cond.values())}


def analyse(res: List[dict]) -> dict:
    ev, comp = [x for r in res for x in r["events"]], [x for r in res for x in r["comparison"]]
    out = {"tests": {}, "also": {}, "further": {}}
    for g in COST:
        first = [x for x in ev if x["group"] == g and x["entry"] == "at once"]
        if first:
            f = np.array([x["further"] for x in first])
            out["further"][g] = {"n": len(f), "median": float(np.median(f)), "over_50": float((f >= .5).mean()), "over_100": float((f >= 1).mean()),
                                 "coins": len({x["coin"] for x in first})}
        for e in ("at once", "after a drop"):
            xs = [x for x in ev if x["group"] == g and x["entry"] == e]
            for n, d in enumerate(HOLDS):
                out["tests"][f"{g}, {e}, {d}d"] = {**judge([x["t"] for x in xs], [x[f"{d}d"]["net"] for x in xs],
                                                          [c[n + 1] for c in comp if c[0] == g], d), "stats": stats([x[f"{d}d"] for x in xs])}
            for key in ["1d"] + [f"{d}d stop {s:.0%}" for d in HOLDS for s in STOPS]:
                out["also"][f"{g}, {e}, {key}"] = stats([x[key] for x in xs])
    out["events"] = ev
    return out


# --- data ---------------------------------------------------------------------------------------------
def old_candles(sym: str) -> list:
    q = quote(sym)
    return sorted({(int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])) for m in OLD
                   for r in _csv_rows(_get(f"{sr.BN}/klines/{q}/1h/{q}-1h-{m}.zip"))})


def old_funding(sym: str) -> list:
    q = quote(sym)
    return sorted({(int(r[0]) // 60000 * 60, float(r[2]), float(r[1])) for m in OLD
                   for r in _csv_rows(_get(f"{sr.BN}/fundingRate/{q}/{q}-fundingRate-{m}.zip"))})


def _count(job):
    name, path, end = job
    got = [(k.group(i), int(k.t[i])) for s in split(json.loads(Path(path).read_text())) for k in [Coin(s)] for i in runs(k, end)]
    return name, got


def counts(venue: str) -> dict:
    jobs = [(f.stem, str(f), WINDOW[venue][1]) for f in sorted((sr.CACHE / venue).glob("*.json"))
            if f.stem not in SKIP and f.stat().st_size > 10]
    with ProcessPoolExecutor(3) as ex:
        return {n: g for n, g in ex.map(_count, jobs, chunksize=8) if g}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=("fetch", "fund", "counts", "run"))
    p.add_argument("--venue", choices=("bn_old", "bn", "hl"))
    p.add_argument("--out")
    a = p.parse_args()
    if a.cmd == "fetch":
        return sr._pool("bn_old", bn_symbols(), old_candles, 24)
    names = counts(a.venue)
    if a.cmd == "counts":
        flat = [g for v in names.values() for g, _ in v]
        print({"venue": a.venue, "coins with runs": len(names), "liquid": flat.count("liquid"), "thin": flat.count("thin")})
    elif a.cmd == "fund":
        g = Gate(900)
        one = {"bn_old": old_funding, "bn": sr.bn_funding, "hl": lambda c: sr.hl_funding(g, c)}[a.venue]
        sr._pool(f"{a.venue}_funding", list(names), one, 3 if a.venue == "hl" else 16)
    else:
        jobs = [(n, str(sr.CACHE / a.venue / f"{n}.json"), str(sr.CACHE / f"{a.venue}_funding" / f"{n}.json"), WINDOW[a.venue][1]) for n in names]
        with ProcessPoolExecutor(3) as ex:
            r = analyse(list(ex.map(coin, jobs, chunksize=4)))
        Path(a.out).write_text(json.dumps(r))
        r.pop("events")
        print(json.dumps(r, indent=1))


if __name__ == "__main__":
    main()
