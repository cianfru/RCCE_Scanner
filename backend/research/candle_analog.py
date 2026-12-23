"""
Do past stretches of Bitcoin candles that look like the latest one say anything about what followed?
(docs/reviews/candle-analog-study.md, declared before any match was computed)

  python -m research.candle_analog fetch
  python -m research.candle_analog run --tf 4h|1d --out JSON

Nothing here runs on the production server.
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np

from research.negative_funding import _get, ts

CACHE = Path(__file__).resolve().parent.parent / "data" / "candle_analog_cache"
START, END, SPLIT = ts("2017-08-17"), ts("2026-12-23"), ts("2023-01-01")
STEP = {"4h": 14400, "1d": 86400}
LENGTHS, KS = (10, 20, 30, 60), (25, 50, 100)
HOLDS = {"4h": (1, 6, 18), "1d": (1, 3, 7)}
WARMUP = {"4h": 2000, "1d": 500}
GAP, COST, AGREE = 60, 0.001, 0.65
Q = (0.10, 0.90)
BAR_P, BAR_GAIN, COVER, BLOCK, BOOT = 0.0025, 0.02, (0.77, 0.83), 20, 10_000


def fetch() -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    for tf, step in STEP.items():
        rows, t = [], START
        while t < END:
            got = json.loads(_get(f"https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval={tf}"
                                  f"&startTime={t * 1000}&endTime={END * 1000 - 1}&limit=1000"))
            if not got:
                break
            rows += [[int(r[0]) // 1000] + [float(x) for x in r[1:5]] for r in got]
            t = rows[-1][0] + step
        (CACHE / f"{tf}.json").write_text(json.dumps(rows))
        print(tf, len(rows), time.strftime("%Y-%m-%d", time.gmtime(rows[0][0])), time.strftime("%Y-%m-%d %H:%M", time.gmtime(rows[-1][0])))


def shapes(ohlc: np.ndarray, L: int):
    """For each candle i >= L: the stretch ending at i as 4L scaled log distances, and its volatility."""
    lg = np.log(ohlc)
    c = lg[:, 3]
    r = np.diff(c, prepend=c[0])
    n = len(c)
    X, vol = np.full((n, 4 * L), np.nan, np.float32), np.full(n, np.nan)
    w = np.lib.stride_tricks.sliding_window_view(lg, L, axis=0)            # (n-L+1, 4, L)
    v = np.lib.stride_tricks.sliding_window_view(r, L).std(axis=1)
    i = np.arange(L, n)
    vol[i] = np.maximum(v[i - L + 1], 1e-6)
    X[i] = ((w[i - L + 1] - c[i, None, None]) / vol[i, None, None]).reshape(len(i), -1)
    return X, vol


def neighbours(X: np.ndarray, L: int, moments: np.ndarray, kmax: int = max(KS)) -> np.ndarray:
    """The kmax nearest earlier stretches per moment: ending GAP or more before it, L or more apart."""
    out = np.full((len(moments), kmax), -1, np.int32)
    ok = np.arange(L, len(X))
    Y = X[ok]
    yy = (Y * Y).sum(1)
    for a in range(0, len(moments), 256):
        ms = moments[a:a + 256]
        D = yy[None, :] + (X[ms] ** 2).sum(1)[:, None] - 2 * X[ms] @ Y.T
        for b, m in enumerate(ms):
            lim = m - GAP - L + 1                                            # candidates end at L .. m-GAP
            if lim < 1:
                continue
            d, take, need = D[b, :lim], 0, min(lim, 600)
            while True:
                near = np.argpartition(d, need - 1)[:need] if need < lim else np.arange(lim)
                near = near[np.argsort(d[near], kind="stable")]
                used, take = np.zeros(lim + 2 * L, bool), 0
                for j in near:
                    if not used[j + L]:
                        out[a + b, take] = ok[j]
                        take += 1
                        used[j + 1:j + 2 * L] = True
                        if take == kmax:
                            break
                if take == kmax or need >= lim:
                    break
                need = min(lim, need * 4)
    return out


def follow(c: np.ndarray, H: int) -> np.ndarray:
    """Log move over the next H candles (nan where unknown)."""
    f = np.full(len(c), np.nan)
    f[:-H] = np.log(c[H:] / c[:-H])
    return f


def pinball(y, lo, hi):
    a = np.maximum(Q[0] * (y - lo), (Q[0] - 1) * (y - lo))
    b = np.maximum(Q[1] * (y - hi), (Q[1] - 1) * (y - hi))
    return a + b


def block_p(x: np.ndarray, seed: int = 7) -> float:
    """One-sided: share of block-resampled means at or below 0."""
    b = len(x) // BLOCK
    g = x[:b * BLOCK].reshape(b, BLOCK).mean(1)
    rnd = np.random.default_rng(seed)
    m = np.concatenate([g[rnd.integers(0, b, (500, b))].mean(1) for _ in range(BOOT // 500)])
    return float(((m <= 0).sum() + 1) / (BOOT + 1))


def scores(c, vol, nb, moments, H, k):
    """Per moment: matched z moves, the actual move, trade returns and both ranges."""
    f = follow(c, H)
    z = f / vol
    N = nb[:, :k]
    full = (N >= 0).all(1) & np.isfinite(f[moments]) & np.isfinite(vol[moments])
    N, m = N[full], moments[full]
    Z = z[N]
    y, s = f[m], vol[m]
    side = np.where(Z.mean(1) >= 0, 1.0, -1.0)
    simple = np.expm1(y)
    lo, hi = (np.quantile(Z, q, axis=1) * s for q in Q)
    # The plain range: every earlier stretch under the same time rule, refreshed at each moment.
    cand = z[np.isfinite(z)]
    pos = np.flatnonzero(np.isfinite(z))
    plo, phi = np.empty(len(m)), np.empty(len(m))
    ends = np.searchsorted(pos, m - GAP, side="right")
    last, val = -1, (0.0, 0.0)
    for i, e in enumerate(ends):
        if last < 0 or e - last >= 25:                                     # percentiles move slowly
            last, val = e, np.quantile(cand[:e], Q)
        plo[i], phi[i] = val[0] * s[i], val[1] * s[i]
    return {"m": m, "net": side * simple - COST, "long": simple - COST, "hit": side * y > 0,
            "agree": np.maximum((Z > 0).mean(1), (Z < 0).mean(1)), "loss": pinball(y, lo, hi), "plain": pinball(y, plo, phi),
            "in": (y >= lo) & (y <= hi), "plain_in": (y >= plo) & (y <= phi), "width": hi - lo, "plain_width": phi - plo}


def run(tf: str) -> dict:
    rows = np.array(json.loads((CACHE / f"{tf}.json").read_text()))
    t, ohlc = rows[:, 0], rows[:, 1:5]
    c = ohlc[:, 3]
    grid, keep = [], {}
    for L in LENGTHS:
        X, vol = shapes(ohlc, L)
        every = np.arange(WARMUP[tf], len(c))
        nb = neighbours(X, L, every)
        for H in HOLDS[tf]:
            pick = np.arange(0, len(every), H)
            for k in KS:
                s = scores(c, vol, nb[pick], every[pick], H, k)
                # A tuning trade must have closed before the unseen years begin.
                tune, new = t[np.minimum(s["m"] + H, len(t) - 1)] < SPLIT, t[s["m"]] >= SPLIT
                g = {"L": L, "k": k, "H": H}
                for name, w in (("tune", tune), ("new", new)):
                    g[name] = {"n": int(w.sum()), "net": float(s["net"][w].mean()), "hit": float(s["hit"][w].mean()),
                               "long": float(s["long"][w].mean()), "gain": float(1 - s["loss"][w].mean() / s["plain"][w].mean())}
                grid.append(g)
                keep[(L, k, H)] = (s, new, vol, pick)
        keep[L] = (X, vol, nb, every)
    d = max(grid, key=lambda g: g["tune"]["net"])
    r = max(grid, key=lambda g: g["tune"]["gain"])
    out = {"tf": tf, "candles": len(c), "grid_profitable": {w: sum(g[w]["net"] > 0 for g in grid) for w in ("tune", "new")},
           "grid_range_better": {w: sum(g[w]["gain"] > 0 for g in grid) for w in ("tune", "new")}, "grid": grid}
    s, w, vol, pick = keep[(d["L"], d["k"], d["H"])]
    net, sure = s["net"][w], (s["agree"] >= AGREE) & w
    p = block_p(net)
    f = follow(c, d["H"])
    z, rnd, chance = f / vol, np.random.default_rng(11), []
    m = s["m"][w]
    for _ in range(200):
        N = (d["L"] + rnd.random((len(m), d["k"])) * (m - GAP - d["L"] + 1)[:, None]).astype(int)
        side = np.where(z[N].mean(1) >= 0, 1.0, -1.0)
        chance.append(float((side * np.expm1(f[m])).mean() - COST))
    cond = {"mean": bool(net.mean() > 0 and p <= BAR_P), "beats long": bool(net.mean() > s["long"][w].mean())}
    out["direction"] = {"setting": {k: d[k] for k in "LkH"}, "tune": d["tune"], "new": d["new"], "p": p, "conditions": cond,
                        "met": all(cond.values()), "agree": {"n": int(sure.sum()), "hit": float(s["hit"][sure].mean()) if sure.any() else None,
                                                               "net": float(s["net"][sure].mean()) if sure.any() else None},
                        "random_beats": float(np.mean([x >= net.mean() for x in chance])), "random_p5_p95": np.quantile(chance, (.05, .95)).tolist()}
    s, w, vol, pick = keep[(r["L"], r["k"], r["H"])]
    diff, p = s["plain"][w] - s["loss"][w], 1.0
    p = block_p(diff)
    cov = float(s["in"][w].mean())
    cond = {"gain": bool(r["new"]["gain"] >= BAR_GAIN and p <= BAR_P), "coverage": COVER[0] <= cov <= COVER[1]}
    out["range"] = {"setting": {k: r[k] for k in "LkH"}, "tune": r["tune"], "new": r["new"], "p": p, "coverage": cov,
                    "plain_coverage": float(s["plain_in"][w].mean()), "width": float(s["width"][w].mean()),
                    "plain_width": float(s["plain_width"][w].mean()), "conditions": cond, "met": all(cond.values())}
    X, vol, nb, every = keep[r["L"]]
    z = follow(c, r["H"]) / vol
    N = nb[-1, :r["k"]]
    N = N[np.isfinite(z[N])]
    out["now"] = {"time": int(t[-1]), "close": float(c[-1]), "vol": float(vol[-1]), "matches": [int(t[i]) for i in N],
                  "moves": (z[N] * vol[-1]).tolist(), "range": (np.quantile(z[N], Q) * vol[-1]).tolist(),
                  "plain": (np.quantile(z[np.isfinite(z)], Q) * vol[-1]).tolist(), "up": float((z[N] > 0).mean())}
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=("fetch", "run"))
    p.add_argument("--tf", choices=tuple(STEP))
    p.add_argument("--out")
    a = p.parse_args()
    if a.cmd == "fetch":
        return fetch()
    r = run(a.tf)
    if a.out:
        Path(a.out).write_text(json.dumps(r))
    r.pop("grid")
    r["now"].pop("matches"), r["now"].pop("moves")
    print(json.dumps(r, indent=1))


if __name__ == "__main__":
    main()
