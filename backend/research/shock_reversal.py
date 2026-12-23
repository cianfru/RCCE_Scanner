"""
Does trading against a 20% hour make money? (docs/reviews/shock-reversal-study.md, declared before any outcome)

Run from backend/:
  python -m research.shock_reversal fetch-bn | fetch-hl        1h candles (resumable)
  python -m research.shock_reversal fund-bn | fund-hl          funding, only for coins with events (resumable)
  python -m research.shock_reversal counts --venue bn|hl       events only: no outcome is read
  python -m research.shock_reversal run --venue bn|hl [--out JSON]

Nothing here runs on the production server.
"""
from __future__ import annotations

import argparse
import bisect
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean, median
from typing import Dict, List, Optional
from urllib.parse import quote

from research.negative_funding import Gate, _csv_rows, _get, bn_symbols, hl_post, ts

HOUR = 3600
SHOCK, SWING = 0.20, 0.30
HISTORY, MIN_VOL = 168, 1_000_000
GAP_H, TAIL_H, QUIET_H = 24, 72, 72
HOLD, HOLDS = 24, (4, 24, 72)
COST = 0.004
STOPS = (0.15, 0.30)
MIN_TRADES, BAR_P, BOOT = 40, 0.005, 10_000
WINDOW = {"bn": (ts("2024-12-01"), ts("2026-12-01")), "hl": (ts("2026-06-01"), ts("2026-12-21"))}
MONTHS = ["2024-12"] + [f"{y}-{m:02d}" for y in (2025, 2026) for m in range(1, 13) if (y, m) <= (2026, 11)]
CACHE = Path(__file__).resolve().parent.parent / "data" / "shock_reversal_cache"
BN = "https://data.binance.vision/data/futures/um/monthly"


# --- rules --------------------------------------------------------------------------------------------
class Coin:
    """1h candles [(open time, open, high, low, close, quote volume)] and funding [(time, rate)]."""

    def __init__(self, candles, funding=()):
        self.c = sorted(candles)
        self.t = [x[0] for x in self.c]
        self.vol = [0.0]
        for x in self.c:
            self.vol.append(self.vol[-1] + x[5])
        self.ft, self.cum = [], [0.0]
        for t, r in sorted(funding):
            self.ft.append(t)
            self.cum.append(self.cum[-1] + r)

    def eligible(self, i: int) -> bool:
        """7 days of candles before i, and $1M traded over the 24 before it."""
        return i >= HISTORY and self.vol[i] - self.vol[i - 24] >= MIN_VOL

    def funding(self, a: int, b: int) -> float:
        """Rates printed in (a, b]."""
        return self.cum[bisect.bisect_right(self.ft, b)] - self.cum[bisect.bisect_right(self.ft, a)]


def move(x) -> float:
    return x[4] / x[1] - 1 if x[1] > 0 else 0.0


def shocks(k: Coin, end: int) -> List[int]:
    out, last = [], None
    for i, x in enumerate(k.c):
        if abs(move(x)) >= SHOCK - 1e-12 and k.eligible(i) and x[0] + HOUR + TAIL_H * HOUR <= end \
                and (last is None or x[0] - last >= GAP_H * HOUR) and i + 1 < len(k.c):
            out.append(i)
            last = x[0]
    return out


def swings(k: Coin, end: int) -> List[int]:
    out, last = [], None
    for i, x in enumerate(k.c):
        if x[3] > 0 and x[2] / x[3] - 1 >= SWING and abs(move(x)) < (x[2] / x[3] - 1) / 2 and k.eligible(i) \
                and x[0] + HOUR + TAIL_H * HOUR <= end and (last is None or x[0] - last >= GAP_H * HOUR) and i + 1 < len(k.c):
            out.append(i)
            last = x[0]
    return out


def trade(k: Coin, i: int, side: int, hold: int = HOLD, stop: Optional[float] = None) -> dict:
    """Enter at candle i's open, side +1 long or -1 short, for `hold` hours."""
    entry, t0 = k.c[i][1], k.c[i][0]
    j_end = bisect.bisect_left(k.t, t0 + hold * HOUR)
    exit_px, exit_t, worst = k.c[j_end - 1][4], k.c[j_end - 1][0] + HOUR, 0.0
    for j in range(i, j_end):
        _, o, h, l, _, _ = k.c[j]
        adverse = (entry - l) / entry if side > 0 else (h - entry) / entry
        worst = max(worst, adverse)
        if stop is not None and adverse >= stop:
            level = entry * (1 - side * stop)
            exit_px = min(o, level) if side > 0 else max(o, level)
            exit_t = k.c[j][0] + HOUR
            break
        if side < 0 and adverse >= 1.0:
            return {"net": -1.0, "worst": worst, "liquidated": True}
    net = side * (exit_px / entry - 1) - side * k.funding(t0, exit_t) - COST
    return {"net": max(net, -1.0), "worst": worst, "liquidated": False}


def ordinary(k: Coin, end: int) -> List[int]:
    """Candles opening at 00:00 UTC, eligible, with no 20% hour in the 72 hours before."""
    hot = [x[0] for x in k.c if abs(move(x)) >= SHOCK - 1e-12]
    out = []
    for i, x in enumerate(k.c):
        if x[0] % 86400 or not k.eligible(i) or x[0] + TAIL_H * HOUR > end:
            continue
        p = bisect.bisect_left(hot, x[0])
        if p and x[0] - hot[p - 1] <= QUIET_H * HOUR:
            continue
        out.append(i)
    return out


def boot_p(trades: List[dict], n: int = BOOT, seed: int = 7) -> float:
    """One-sided: the share of day-resampled means at or below 0."""
    days: Dict[int, List[float]] = {}
    for x in trades:
        days.setdefault(x["t"] // 86400, []).append(x["net"])
    g = [(sum(v), len(v)) for v in days.values()]
    rnd, bad = random.Random(seed), 0
    for _ in range(n):
        s = rnd.choices(g, k=len(g))
        bad += sum(a for a, _ in s) <= 0
    return (bad + 1) / (n + 1)


def stats(xs: List[dict]) -> dict:
    if not xs:
        return {"n": 0}
    v = sorted(x["net"] for x in xs)
    w = sorted(x["worst"] for x in xs)
    return {"n": len(v), "mean": mean(v), "median": median(v), "win": sum(a > 0 for a in v) / len(v), "worst": v[0],
            "p10": v[len(v) // 10], "best": v[-1], "median_adverse": median(w), "adverse_30": sum(a >= .3 for a in w) / len(w),
            "liquidated": sum(x["liquidated"] for x in xs)}


def judge(ev: List[dict], comp: List[dict]) -> dict:
    if len(ev) < MIN_TRADES or not comp:
        return {"met": False, "reason": "too few trades", "n": len(ev)}
    e = sorted(ev, key=lambda x: x["t"])
    h = [mean(x["net"] for x in p) for p in (e[:len(e) // 2], e[len(e) // 2:])]
    m, md, cm, p = mean(x["net"] for x in e), median(x["net"] for x in e), mean(x["net"] for x in comp), boot_p(e)
    cond = {"mean": m > 0 and p <= BAR_P, "median": md > 0, "comparison": m > cm, "halves": min(h) > 0}
    return {"met": all(cond.values()), "conditions": cond, "n": len(e), "mean": m, "p": p, "median": md,
            "comparison_mean": cm, "halves": h, "days": len({x["t"] // 86400 for x in e})}


def rate_before(k: Coin, t: int, raw) -> float:
    """The last print's hourly rate at or before t."""
    j = bisect.bisect_right(k.ft, t) - 1
    return raw[j] if j >= 0 else 0.0


def analyse(data: Dict[str, tuple], end: int) -> dict:
    fam = {"up": [], "down": []}
    comp = {"up": [], "down": []}
    alt = {f: {} for f in fam}
    sw = []
    for name, (candles, prints) in sorted(data.items()):
        k = Coin(candles, [(t, r) for t, r, _ in prints])
        hourly = [r / h for _, r, h in sorted(prints)]
        evs = shocks(k, end)
        sides = set()
        for i in evs:
            f = "up" if move(k.c[i]) > 0 else "down"
            side = -1 if f == "up" else 1
            sides.add(f)
            base = {"coin": name, "t": k.c[i + 1][0], "move": move(k.c[i]), "vol": k.vol[i] - k.vol[i - 24],
                    "rate": rate_before(k, k.c[i][0] + HOUR, hourly)}
            fam[f].append({**base, **trade(k, i + 1, side)})
            for h in HOLDS:
                if h != HOLD:
                    alt[f].setdefault(f"hold {h}h", []).append({**base, **trade(k, i + 1, side, h)})
            for s in STOPS:
                alt[f].setdefault(f"stop {s:.0%}", []).append({**base, **trade(k, i + 1, side, HOLD, s)})
        if sides:
            for i in ordinary(k, end):
                for f in sides:
                    comp[f].append({"t": k.c[i][0], **trade(k, i, -1 if f == "up" else 1)})
        for i in swings(k, end):
            _, o, h, l, _, _ = k.c[i]
            sw.append({"coin": name, "t": k.c[i + 1][0], **trade(k, i + 1, -1 if h / o >= o / l else 1)})
    out = {"swings": stats(sw), "families": {}}
    for f, ev in fam.items():
        sp = {"move 20-40%": lambda x: abs(x["move"]) < .4, "move 40%+": lambda x: abs(x["move"]) >= .4,
              "volume < $10M": lambda x: x["vol"] < 1e7, "volume $10-50M": lambda x: 1e7 <= x["vol"] < 5e7,
              "volume >= $50M": lambda x: x["vol"] >= 5e7, "funding <= -0.1%/h": lambda x: x["rate"] <= -.001,
              "funding >= +0.1%/h": lambda x: x["rate"] >= .001, "funding between": lambda x: abs(x["rate"]) < .001}
        out["families"][f] = {"verdict": judge(ev, comp[f]), "trades": stats(ev), "comparison": stats(comp[f]),
                              "coins": len({x["coin"] for x in ev}), "also": {a: stats(v) for a, v in alt[f].items()},
                              "splits": {a: stats([x for x in ev if q(x)]) for a, q in sp.items()}, "list": ev}
    return out


# --- data ---------------------------------------------------------------------------------------------
def _pool(kind: str, names: List[str], one, workers: int) -> None:
    d = CACHE / kind
    d.mkdir(parents=True, exist_ok=True)
    todo = [n for n in names if not (d / f"{n}.json").exists()]
    lock, n = threading.Lock(), [0]
    print(f"{kind}: {len(names)}, {len(todo)} to read", flush=True)

    def go(name):
        tmp = d / f"{name}.tmp"
        tmp.write_text(json.dumps(one(name)))
        tmp.rename(d / f"{name}.json")
        with lock:
            n[0] += 1
            if n[0] % 50 == 0:
                print(f"{kind} {n[0]}/{len(todo)}", flush=True)
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(go, todo))
    print(f"{kind} done", flush=True)


def bn_candles(sym: str) -> list:
    q = quote(sym)
    return sorted({(int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[7])) for m in MONTHS
                   for r in _csv_rows(_get(f"{BN}/klines/{q}/1h/{q}-1h-{m}.zip"))})


def bn_funding(sym: str) -> list:
    q = quote(sym)
    return sorted({(int(r[0]) // 60000 * 60, float(r[2]), float(r[1])) for m in MONTHS
                   for r in _csv_rows(_get(f"{BN}/fundingRate/{q}/{q}-fundingRate-{m}.zip"))})


def hl_candles(gate: Gate, coin: str) -> list:
    a, b = WINDOW["hl"]
    r = hl_post(gate, {"type": "candleSnapshot", "req": {"coin": coin, "interval": "1h", "startTime": a * 1000,
                                                       "endTime": b * 1000 - 1}}, 105)
    return sorted({(int(c["t"]) // 1000, float(c["o"]), float(c["h"]), float(c["l"]), float(c["c"]),
                    float(c["v"]) * float(c["c"])) for c in r if a <= int(c["t"]) // 1000 < b})


def hl_funding(gate: Gate, coin: str) -> list:
    a, b = (x * 1000 for x in WINDOW["hl"])
    out = []
    while a < b:
        r = hl_post(gate, {"type": "fundingHistory", "coin": coin, "startTime": a, "endTime": b - 1}, 45)
        out += [(int(x["time"]) // 60000 * 60, float(x["fundingRate"]), 1.0) for x in r]
        if len(r) < 500:
            break
        a = int(r[-1]["time"]) + 1
    return sorted(set(out))


def candles(venue: str) -> Dict[str, list]:
    return {f.stem: json.loads(f.read_text()) for f in sorted((CACHE / venue).glob("*.json"))}


def with_events(venue: str) -> List[str]:
    end = WINDOW[venue][1]
    return [c for c, x in candles(venue).items() if x and (shocks(Coin(x), end) or swings(Coin(x), end))]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=("fetch-bn", "fetch-hl", "fund-bn", "fund-hl", "counts", "run"))
    p.add_argument("--venue", choices=("bn", "hl"))
    p.add_argument("--out")
    a = p.parse_args()
    if a.cmd == "fetch-bn":
        _pool("bn", bn_symbols(), bn_candles, 16)
    elif a.cmd == "fund-bn":
        _pool("bn_funding", with_events("bn"), bn_funding, 16)
    elif a.cmd == "fetch-hl":
        g = Gate(1000)
        _pool("hl", [u["name"] for u in hl_post(g, {"type": "meta"}, 20)["universe"]], lambda c: hl_candles(g, c), 3)
    elif a.cmd == "fund-hl":
        g = Gate(1000)
        _pool("hl_funding", with_events("hl"), lambda c: hl_funding(g, c), 3)
    elif a.cmd == "counts":
        end, up, down, sw, coins, read = WINDOW[a.venue][1], 0, 0, 0, 0, 0
        for x in candles(a.venue).values():
            if not x:
                continue
            read += 1
            k = Coin(x)
            e = shocks(k, end)
            up += sum(move(k.c[i]) > 0 for i in e)
            down += sum(move(k.c[i]) < 0 for i in e)
            sw += len(swings(k, end))
            coins += bool(e)
        print({"venue": a.venue, "coins with candles": read, "coins with shocks": coins, "up": up, "down": down, "swings": sw})
    else:
        x = candles(a.venue)
        data = {c: (x[c], json.loads((CACHE / f"{a.venue}_funding" / f"{c}.json").read_text())) for c in with_events(a.venue)}
        r = analyse(data, WINDOW[a.venue][1])
        if a.out:
            Path(a.out).write_text(json.dumps(r))
        for f in r["families"].values():
            f.pop("list")
        print(json.dumps(r, indent=1))


if __name__ == "__main__":
    main()
