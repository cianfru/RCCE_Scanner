"""
Four market-wide signs around turns (docs/reviews/market-turns-study.md, declared before any outcome).

  python -m research.market_turns build            universe, both breadths, new lows, moving together (about 25 minutes, resumable)
  python -m research.market_turns shape            counts and event days only: no outcome is read
  python -m research.market_turns run --out JSON
"""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from research.market_turns_data import CACHE, END, OI_START

DAY, BAR = 86400, 14400
TOP, OI_TOP, CORR_TOP, MIN_COINS = 100, 25, 50, 30
MIN_BARS, WINDOW, GAP = 200, 600, 5
UP = ("MARKUP", "BLOWOFF")
FIRST, LAST = 17897, END // DAY - 1                    # from 1 January 2019, once MIN_COINS qualify, to the newest close
SPLIT = 19358                                          # 1 January 2023: the second half starts
FUTURES = {"SHIB": "1000SHIB", "PEPE": "1000PEPE", "BONK": "1000BONK", "FLOKI": "1000FLOKI", "LUNC": "1000LUNC",
           "XEC": "1000XEC", "1000SATS": "1000SATS", "1000CAT": "1000CAT", "BTTC": "1000BTTC"}
# --- declared
FAST_HI, SLOW_LO, FAST_LO, SLOW_HI = 0.70, 0.25, 0.30, 0.55
OI_DAYS, FLUSH, BUILD = 14, -0.20, 0.15
LOOK, WAIT, NEAR, BOUNCE, BROAD, FEWER = 60, 7, 0.03, 0.05, 0.30, 0.5
PCT_DAYS, PCT_MIN, HOT, COOL, LATELY = 365, 180, 0.90, 0.70, 14
APART, TOL, H = 30, 0.10, 30
MIN_N, MIN_HALF, EDGE, BAR_P, DRAWS = 8, 3, 0.05, 0.02, 10_000


# --- candles ------------------------------------------------------------------------------------------
def segments(a: np.ndarray) -> list:
    """A pair's candles split where more than GAP days are missing (a ticker used again is another coin)."""
    if not len(a):
        return []
    cut = np.flatnonzero(np.diff(a[:, 0]) > GAP * DAY) + 1
    return [s for s in np.split(a, cut) if len(s)]


def daily(a: np.ndarray) -> dict:
    """UTC days from 4h candles [open time, o, h, l, c, volume, dollars]; a day's close is its last candle's."""
    d = (a[:, 0] // DAY).astype(int)
    u, i = np.unique(d, return_index=True)
    j = np.append(i[1:], len(d))
    return {"day": u, "open": a[i, 1], "high": np.maximum.reduceat(a[:, 2], i), "low": np.minimum.reduceat(a[:, 3], i),
            "close": a[j - 1, 4], "volume": np.add.reduceat(a[:, 5], i), "usd": np.add.reduceat(a[:, 6], i), "end": j}


def load() -> dict:
    out = {}
    for f in sorted((CACHE / "k4h").glob("*.npy")):
        for n, s in enumerate(segments(np.load(f))):
            out[f"{f.stem}#{n}"] = s
    return out


def universe(ds: dict) -> dict:
    """{day: [names]}: the TOP coins by 30-day dollar volume with a close that day and MIN_BARS days of history."""
    score: dict = {}
    for n, d in ds.items():
        if len(d["day"]) <= MIN_BARS:
            continue
        c = np.concatenate([[0.0], np.cumsum(d["usd"])])
        for i in range(MIN_BARS - 1, len(d["day"])):
            if FIRST <= d["day"][i] <= LAST:
                score.setdefault(int(d["day"][i]), []).append((c[i + 1] - c[i - 29], n))
    return {t: [n for _, n in sorted(v, reverse=True)[:TOP]] for t, v in score.items() if len(v) >= MIN_COINS}


def _engine(job):
    """[day, fast regime up, slow regime up, fast z, slow z] for one coin on its days."""
    name, a, days = job
    f = CACHE / "regimes" / f"{name}.json"
    if f.exists():
        return name, json.loads(f.read_text())
    from engines.rcce_engine import compute_rcce
    d, out = daily(a), []
    fast = {"timestamp": a[:, 0] * 1000, "open": a[:, 1], "high": a[:, 2], "low": a[:, 3], "close": a[:, 4], "volume": a[:, 5]}
    slow = {"timestamp": d["day"] * DAY * 1000.0, **{k: d[k] for k in ("open", "high", "low", "close", "volume")}}
    pos = {int(t): i for i, t in enumerate(d["day"])}
    for t in days:
        i, j = pos[t] + 1, int(d["end"][pos[t]])
        q = compute_rcce({k: v[max(0, j - WINDOW):j] for k, v in fast.items()})
        s = compute_rcce({k: v[max(0, i - WINDOW):i] for k, v in slow.items()})
        out.append([t, int(q.get("regime") in UP), int(s.get("regime") in UP), round(float(q.get("z_score") or 0), 3), round(float(s.get("z_score") or 0), 3)])
    f.write_text(json.dumps(out))
    return name, out


def together(m: np.ndarray) -> float:
    """Average pairwise correlation of the columns' returns."""
    s = m.std(0)
    m = (m[:, s > 0] - m[:, s > 0].mean(0)) / s[s > 0]
    n = m.shape[1]
    return float((m.sum(1).var() - n) / (n * (n - 1))) if n >= 10 else np.nan


def build() -> None:
    (CACHE / "regimes").mkdir(exist_ok=True)
    raw = load()
    ds = {n: daily(a) for n, a in raw.items()}
    uni = universe(ds)
    days = sorted(uni)
    need: dict = {}
    for t in days:
        for n in uni[t]:
            need.setdefault(n, []).append(t)
    want: dict = {}                                      # open interest: the basket's coins on the day and the next
    for t in days:
        if (t + 1) * DAY >= OI_START:
            for n in basket(uni[t]):
                want.setdefault(future(n), set()).update((t + 1, t + 2))
    top = END // DAY
    (CACHE / "oi_need.json").write_text(json.dumps({k: sorted(x for x in v if x <= top - 1) for k, v in want.items()}))
    print(len(days), "days,", len(need), "coins,", sum(map(len, need.values())), "coin days", flush=True)
    reg = {}
    with ProcessPoolExecutor(4) as ex:
        for k, (n, r) in enumerate(ex.map(_engine, [(n, raw[n], v) for n, v in sorted(need.items(), key=lambda x: -len(x[1]))])):
            reg[n] = {x[0]: x[1:] for x in r}
            if k % 50 == 0:
                print(k, "of", len(need), time.strftime("%H:%M:%S"), flush=True)
    rows = []
    at = {n: {int(t): i for i, t in enumerate(d["day"])} for n, d in ds.items()}
    t4 = {n: {int(x): i for i, x in enumerate(a[:, 0])} for n, a in raw.items()}
    for t in days:
        r = [reg[n][t] for n in uni[t]]
        lo = hi = 0
        for n in uni[t]:
            i, c = at[n][t], ds[n]["close"]
            w = c[max(0, i - LOOK + 1):i + 1]
            lo += c[i] <= w.min()
            hi += c[i] >= w.max()
        cols = []
        for n in uni[t][:CORR_TOP]:
            j = t4[n].get(t * DAY + 5 * BAR)
            if j is not None and j >= 84 and raw[n][j - 84, 0] == t * DAY + 5 * BAR - 84 * BAR:
                cols.append(np.diff(np.log(raw[n][j - 84:j + 1, 4])))
        rows.append({"day": t, "n": len(r), "fast": sum(x[0] for x in r) / len(r), "slow": sum(x[1] for x in r) / len(r),
                     "z": float(np.median([x[3] for x in r])), "lows": lo / len(r), "highs": hi / len(r),
                     "corr": together(np.array(cols).T) if len(cols) >= 10 else None, "names": uni[t]})
    (CACHE / "rows.json").write_text(json.dumps(rows))
    (CACHE / "closes.json").write_text(json.dumps({n: [int(ds[n]["day"][0]), [int(x) for x in ds[n]["day"]], ds[n]["close"].tolist()] for n in need}))
    print("built", flush=True)


def future(name: str) -> str:
    base = name.split("#")[0][:-4]
    return FUTURES.get(base, base) + "USDT"


def basket(names: list) -> list:
    lead = [n for n in names if n.split("#")[0] in ("BTCUSDT", "ETHUSDT")]
    return lead + [n for n in names if n not in lead][:OI_TOP]


# --- readings -----------------------------------------------------------------------------------------
class Market:
    def __init__(self, rows: list, closes: dict, oi: dict):
        self.rows, self.t = rows, [r["day"] for r in rows]
        self.by = {r["day"]: r for r in rows}
        self.c = {n: (np.array(d), np.array(v)) for n, (_, d, v) in closes.items()}
        self.btcs = sorted(n for n in self.c if n.startswith("BTCUSDT#"))
        self.oi, self._out = self.chain(oi), {}
        self.pct = self.ranks()

    def price(self, n: str, t: int):
        """The coin's close on day t, or its last one if it stopped trading."""
        d, v = self.c[n]
        i = int(np.searchsorted(d, t, "right")) - 1
        return v[i] if i >= 0 else None

    def btc(self, t: int):
        n = next((n for n in self.btcs if self.c[n][0][0] <= t), None)
        return self.price(n, t) if n else None

    def change(self, t: int, h: int):
        """(typical coin, BTC) from day t's close to h days later (or earlier); the coins of day t."""
        if (t, h) not in self._out:
            e = t + h
            if e > self.t[-1] or self.btc(e) is None:
                self._out[(t, h)] = None
            else:
                v = [self.price(n, e) / self.price(n, t) - 1 if h > 0 else self.price(n, t) / p - 1 for n in self.by[t]["names"]
                     if not n.startswith("BTCUSDT") and (p := self.price(n, e))]
                b = self.btc(e) / self.btc(t) - 1 if h > 0 else self.btc(t) / self.btc(e) - 1
                self._out[(t, h)] = (float(np.median(v)), float(b))
        return self._out[(t, h)]

    def chain(self, oi: dict) -> dict:
        """An index of open interest counted in coins, weighted by the day before's dollars: price moves do not move it."""
        out, level = {}, 1.0
        for r in self.rows:
            t = r["day"]
            if t not in self.by or t - 1 not in self.by or t * DAY < OI_START:
                continue
            a = b = 0.0
            for n in basket(self.by[t - 1]["names"]):
                x = oi.get(future(n), {})
                p, q = x.get(str(t)), x.get(str(t + 1))              # a file's first reading is the close of the day before
                if p and q and p[0] > 0 and p[1] > 0 and 0.2 < q[0] / p[0] < 5:
                    a += p[1]
                    b += q[0] * p[1] / p[0]
            if a > 0:
                level *= b / a
                out[t] = level
        return out

    def ranks(self) -> dict:
        out, v = {}, [(r["day"], r["corr"]) for r in self.rows if r["corr"] is not None and np.isfinite(r["corr"])]
        for i, (t, x) in enumerate(v):
            w = [y for d, y in v[max(0, i - PCT_DAYS):i] if t - d <= PCT_DAYS]
            if len(w) >= PCT_MIN:
                out[t] = float(np.mean([y <= x for y in w]))
        return out

    # --- the eight signs: true on a day, from that day and before
    def gap_up(self, t):
        r = self.by[t]
        return r["fast"] >= FAST_HI and r["slow"] <= SLOW_LO

    def gap_down(self, t):
        r = self.by[t]
        return r["fast"] <= FAST_LO and r["slow"] >= SLOW_HI

    def oi_change(self, t):
        a, b = self.oi.get(t - OI_DAYS), self.oi.get(t)
        return b / a - 1 if a and b else None

    def flush(self, t):
        x = self.oi_change(t)
        return x is not None and x <= FLUSH

    def build_up(self, t):
        x = self.oi_change(t)
        return x is not None and x >= BUILD

    def _retest(self, t, s, key):
        """s +1: BTC back near its low with fewer coins at new lows; -1: near its high with fewer at new highs."""
        past = [d for d in range(t - LOOK, t - WAIT + 1) if d in self.by]
        if len(past) < LOOK - WAIT:
            return False
        a = min(past, key=lambda d: s * self.btc(d))
        before = [s * self.btc(d) for d in range(a - LOOK + 1, a + 1) if self.btc(d) is not None]
        if len(before) < LOOK or s * self.btc(a) > min(before):
            return False
        pa, p = self.btc(a), self.btc(t)
        turn = max(s * self.btc(d) for d in range(a, t + 1))
        near = p <= pa * (1 + NEAR) if s > 0 else p >= pa * (1 - NEAR)
        moved = turn >= pa * (1 + BOUNCE) if s > 0 else -turn <= pa * (1 - BOUNCE)
        then = max(self.by[d][key] for d in range(a - 2, a + 3) if d in self.by)
        now = max(self.by[d][key] for d in range(t - 2, t + 1) if d in self.by)
        return bool(near and moved and then >= BROAD and now <= FEWER * then)

    def sellers_out(self, t):
        return self._retest(t, 1, "lows")

    def buyers_out(self, t):
        return self._retest(t, -1, "highs")

    def _lately(self, t):
        return [self.pct[d] for d in range(t - LATELY, t) if d in self.pct]

    def panic_eases(self, t):
        w, m = self._lately(t), self.change(t, -30)
        return t in self.pct and bool(w) and max(w) >= HOT and self.pct[t] <= COOL and m is not None and m[0] < 0

    def calm_ends(self, t):
        w, m = self._lately(t), self.change(t, -30)
        return t in self.pct and bool(w) and min(w) <= 1 - HOT and self.pct[t] >= 1 - COOL and m is not None and m[0] > 0

    def events(self, sign) -> list:
        """Days the sign turns on, at least APART days after the last one counted."""
        out, was = [], False
        for t in self.t:
            on = bool(sign(t))
            if on and not was and (not out or t - out[-1] >= APART):
                out.append(t)
            was = on
        return out


SIGNS = [("1 up", "4H recovered, daily washed out", "gap_up", 1), ("1 down", "4H broken, daily still broad", "gap_down", -1),
         ("2 up", "open interest flushed", "flush", 1), ("2 down", "open interest built up", "build_up", -1),
         ("3 up", "BTC near its low, fewer new lows", "sellers_out", 1), ("3 down", "BTC near its high, fewer new highs", "buyers_out", -1),
         ("4 up", "panic easing", "panic_eases", 1), ("4 down", "calm ending", "calm_ends", -1)]


def pool(m: Market, t: int, events: list) -> list:
    """Days at a similar daily breadth, with an outcome, outside the 30 days after any event."""
    near = {d for e in events for d in range(e, e + APART + 1)}
    s = m.by[t]["slow"]
    return [d for d in m.t if d not in near and abs(m.by[d]["slow"] - s) <= TOL + 1e-9 and m.change(d, H) is not None]


def judge(m: Market, events: list, way: int, k: int = 0, h: int = H, seed: int = 5) -> dict:
    ev = [e for e in events if m.change(e, h) is not None]
    pools = [np.array([m.change(d, h)[k] for d in pool(m, e, events) if m.change(d, h) is not None]) for e in ev]
    ev, pools = [e for e, p in zip(ev, pools) if len(p)], [p for p in pools if len(p)]
    if not ev:
        return {"n": 0, "met": False}
    v = np.array([m.change(e, h)[k] for e in ev])
    x = v - np.array([np.median(p) for p in pools])
    rnd = np.random.default_rng(seed)
    draws = np.median(np.array([p[rnd.integers(0, len(p), DRAWS)] for p in pools]), axis=0)
    p = float((np.sum(way * draws >= way * np.median(v)) + 1) / (DRAWS + 1))
    first = np.array([e < SPLIT for e in ev])
    half = [float(np.median(x[w])) if w.sum() else None for w in (first, ~first)]
    cond = {"enough": len(ev) >= MIN_N and min(first.sum(), (~first).sum()) >= MIN_HALF, "edge": bool(way * np.median(x) >= EDGE),
            "chance": p <= BAR_P, "halves": all(y is not None and way * y > 0 for y in half)}
    return {"n": len(ev), "halves_n": [int(first.sum()), int((~first).sum())], "median": float(np.median(v)), "comparison": float(np.median(v - x)),
            "excess": float(np.median(x)), "right_way": int((way * x > 0).sum()), "rose": int((v > 0).sum()), "p": p, "halves": half,
            "conditions": cond, "met": all(cond.values())}


def iso(t: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t * DAY))


def market() -> Market:
    oi = {f.stem: json.loads(f.read_text()) for f in (CACHE / "oi").glob("*.json")} if (CACHE / "oi").exists() else {}
    return Market(json.loads((CACHE / "rows.json").read_text()), json.loads((CACHE / "closes.json").read_text()), oi)


def shape() -> None:
    m = market()
    print(iso(m.t[0]), iso(m.t[-1]), len(m.t), "days; oi", len(m.oi), "corr", len(m.pct))
    q = lambda v: [round(float(x), 2) for x in np.quantile(v, (.05, .1, .25, .5, .75, .9, .95))]
    for k in ("fast", "slow", "lows", "highs"):
        print(k, q([r[k] for r in m.rows]))
    print("oi 14d", q([x for t in m.t if (x := m.oi_change(t)) is not None]))
    for s, name, f, _ in SIGNS:
        e = m.events(getattr(m, f))
        print(s, name, len(e), "first half", sum(x < SPLIT for x in e), [iso(x) for x in e])


def run(out: str) -> None:
    m = market()
    res: dict = {"days": [iso(m.t[0]), iso(m.t[-1]), len(m.t)], "signs": {}}
    ev = {}
    for s, name, f, way in SIGNS:
        e = ev[s] = m.events(getattr(m, f))
        res["signs"][s] = {"name": name, "deciding": judge(m, e, way), "btc30": judge(m, e, way, 1), "coin60": judge(m, e, way, 0, 60),
                           "btc60": judge(m, e, way, 1, 60),
                           "list": [[iso(x), round(m.by[x]["fast"], 2), round(m.by[x]["slow"], 2), m.change(x, 30), m.change(x, 60)] for x in e]}
    agree: dict = {}
    for t in m.t:
        n = sum(any(0 <= t - e <= APART for e in ev[s]) * w for s, _, _, w in SIGNS)
        agree.setdefault(n, []).append(t)
    res["agree"] = {n: {"days": len(d), "coin30": float(np.median([m.change(t, H)[0] for t in d if m.change(t, H)] or [np.nan])),
                        "btc30": float(np.median([m.change(t, H)[1] for t in d if m.change(t, H)] or [np.nan]))} for n, d in sorted(agree.items())}
    t = m.t[-1]
    res["today"] = {**{k: m.by[t][k] for k in ("day", "fast", "slow", "z", "lows", "highs", "corr")}, "oi14": m.oi_change(t), "corr_rank": m.pct.get(t),
                    "on": [s for s, _, f, _ in SIGNS if getattr(m, f)(t)], "lately": {s: iso(e[-1]) for s, e in ev.items() if e and t - e[-1] <= APART}}
    Path(out).write_text(json.dumps(res, default=lambda x: x.item()))          # numpy scalars
    print(json.dumps({k: v for k, v in res.items() if k != "signs"}, indent=1, default=lambda x: x.item()))
    for s, x in res["signs"].items():
        print(s, x["name"], json.dumps(x["deciding"], default=lambda v: v.item()))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=("build", "shape", "run"))
    p.add_argument("--out")
    a = p.parse_args()
    {"build": build, "shape": shape, "run": lambda: run(a.out)}[a.cmd]()
