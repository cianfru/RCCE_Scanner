"""The market turns study's readings and rules (docs/reviews/market-turns-study.md), on made-up markets."""
import numpy as np

from research import market_turns as k
from research.market_turns_data import OI_START

D0 = OI_START // k.DAY + 5
N = 500


def make(btc=None, n=N, fast=0.5, slow=0.2, lows=0.1, highs=0.1, corr=None, coin=None, oi=None):
    f = lambda x, i: x[i] if hasattr(x, "__len__") else x
    btc = np.full(n, 100.0) if btc is None else np.asarray(btc, float)
    coin = btc if coin is None else np.asarray(coin, float)
    names = ["BTCUSDT#0"] + [f"C{i}USDT#0" for i in range(5)]
    rows = [{"day": D0 + i, "n": 6, "fast": f(fast, i), "slow": f(slow, i), "z": 0, "lows": f(lows, i), "highs": f(highs, i),
             "corr": None if corr is None else corr[i], "names": names} for i in range(n)]
    d = list(range(D0, D0 + n))
    closes = {m: [D0, d, (btc if m.startswith("BTC") else coin).tolist()] for m in names}
    return k.Market(rows, closes, oi or {})


def test_segments_and_daily_candles():
    a = np.array([[i * k.BAR, 1 + i, 2 + i, i, 1.5 + i, 1, 10] for i in range(12)], float)
    d = k.daily(a)
    assert list(d["day"]) == [0, 1] and list(d["open"]) == [1, 7] and list(d["close"]) == [6.5, 12.5]
    assert list(d["high"]) == [7, 13] and list(d["low"]) == [0, 6] and list(d["usd"]) == [60, 60] and list(d["end"]) == [6, 12]
    b = a.copy()
    b[6:, 0] += 10 * k.DAY
    assert [len(s) for s in k.segments(b)] == [6, 6] and len(k.segments(a)) == 1


def test_together():
    r = np.random.default_rng(0)
    x = r.normal(size=84)
    assert abs(k.together(np.array([x] * 12).T) - 1) < 1e-9
    assert abs(k.together(r.normal(size=(4000, 12)))) < 0.02
    y = r.normal(size=(300, 12)) + r.normal(size=(300, 1))
    c = np.corrcoef(y.T)
    assert abs(k.together(y) - c[np.triu_indices(12, 1)].mean()) < 1e-9


def test_a_coin_that_stops_trading_keeps_its_last_price():
    m = make()
    m.c["C0USDT#0"] = (np.arange(D0, D0 + 10), np.linspace(100, 10, 10))
    assert m.price("C0USDT#0", D0 + 40) == 10 and m.price("C0USDT#0", D0 - 1) is None


def test_open_interest_index_ignores_price_and_new_coins():
    oi = {}
    for i in range(40):
        lvl = 100.0 if i < 20 else 70.0
        oi.setdefault("BTCUSDT", {})[str(D0 + i)] = [lvl, lvl * (50 + i)]           # price rises, coins flat, then -30%
        if i > 10:
            oi.setdefault("C0USDT", {})[str(D0 + i)] = [1e6, 1e6]                    # joins later: no jump
    m = make(oi=oi)
    assert abs(m.oi[D0 + 11] / m.oi[D0 + 1] - 1) < 1e-9
    assert m.oi[D0 + 19] < m.oi[D0 + 18] and m.oi_change(D0 + 5) is None


def test_gap_signs_and_events_are_spaced():
    fast = np.full(N, 0.5)
    fast[100:110] = 0.8
    fast[115:120] = 0.8                                    # within 30 days: not counted
    fast[150:152] = 0.7
    m = make(fast=fast)
    assert m.events(m.gap_up) == [D0 + 100, D0 + 150]
    assert make(fast=fast, slow=0.3).events(make(fast=fast, slow=0.3).gap_up) == []
    m = make(fast=0.2, slow=0.6)
    assert m.gap_down(D0 + 3) and not m.gap_up(D0 + 3)


def retest(second_lows):
    p = np.full(N, 100.0)
    p[180:200] = np.linspace(100, 70, 20)                  # low at 199
    p[200:210] = np.linspace(71, 80, 10)
    p[210:220] = np.linspace(79, 71, 10)                   # back near the low at 219
    p[220:] = 90
    lows = np.full(N, 0.05)
    lows[195:200] = 0.6
    lows[215:220] = second_lows
    return p, lows


def test_sellers_running_out_and_its_mirror():
    p, lows = retest(0.2)
    m = make(p, lows=lows)
    assert m.events(m.sellers_out) == [D0 + 219] or m.events(m.sellers_out) == [D0 + 218]
    p, lows = retest(0.5)
    m = make(p, lows=lows)
    assert m.events(m.sellers_out) == []                   # as many new lows as before
    p, highs = retest(0.2)
    m = make(200 - p, highs=highs)
    assert len(m.events(m.buyers_out)) == 1 and m.events(m.sellers_out) == []


def test_panic_easing_and_calm_ending():
    corr = 0.5 + 0.02 * np.sin(np.arange(N))               # its middle stays under the 70th percentile
    corr[380:400] = 0.5
    corr[400:405], corr[405:420] = 0.9, 0.5
    down = np.linspace(100, 50, N)
    m, up = make(down, corr=corr.tolist()), make(200 - down, corr=corr.tolist())
    assert not m.panic_eases(D0 + 404) and m.panic_eases(D0 + 405) and not m.panic_eases(D0 + 419)
    assert not up.panic_eases(D0 + 405)                    # only after a falling month
    corr[400:405] = 0.1
    m, up = make(down, corr=corr.tolist()), make(200 - down, corr=corr.tolist())
    assert not up.calm_ends(D0 + 404) and up.calm_ends(D0 + 405) and not m.calm_ends(D0 + 405)


def test_the_future_never_changes_a_sign():
    r = np.random.default_rng(8)
    p = 100 * np.exp(np.cumsum(r.normal(0, .03, N)))
    kw = dict(fast=r.random(N), slow=r.random(N), lows=r.random(N), highs=r.random(N))
    corr = r.random(N).tolist()
    oi = {"BTCUSDT": {str(D0 + i): [x, x] for i, x in enumerate(100 * np.exp(np.cumsum(r.normal(0, .06, N))))}}
    full, cut = make(p, corr=corr, oi=oi, **kw), 420
    part = make(p[:cut], n=cut, corr=corr, oi={"BTCUSDT": {d: v for d, v in oi["BTCUSDT"].items() if int(d) <= D0 + cut}}, **kw)
    seen = 0
    for _, _, f, _ in k.SIGNS:
        a = [t for t in full.events(getattr(full, f)) if t < D0 + cut]
        assert a == part.events(getattr(part, f))
        seen += len(a)
    assert seen > 20


def test_judge_needs_the_edge_the_halves_and_enough_events():
    n = 3400
    m = make(n=n)
    m.t = [k.SPLIT - 1700 + i for i in range(n)]
    m.by = {t: {"slow": 0.2} for t in m.t}
    ev = [k.SPLIT + d for d in (-1500, -1200, -900, -600, 100, 400, 700, 1000, 1300)]
    r = np.random.default_rng(1)
    base = {t: float(r.normal(-.05, .1)) for t in m.t}
    m.change = lambda t, h: (0.2 if t in ev else base[t], 0.0)
    x = k.judge(m, ev, 1)
    assert x["met"] and x["n"] == 9 and x["halves_n"] == [4, 5] and x["right_way"] == 9
    assert not k.judge(m, ev, -1)["met"]
    assert not k.judge(m, ev[:7], 1)["conditions"]["enough"]
    assert not k.judge(m, ev[4:] + [k.SPLIT + 1400 + 31 * i for i in range(5)], 1)["conditions"]["enough"]     # one half only
