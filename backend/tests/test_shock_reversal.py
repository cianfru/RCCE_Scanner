"""The shock reversal study's rules (docs/reviews/shock-reversal-study.md), on made-up candles."""
from research import shock_reversal as s

H = s.HOUR
T0 = s.ts("2026-07-01")
END = T0 + 1000 * H


def flat(n=400, vol=100_000.0):
    return [[T0 + i * H, 1.0, 1.0, 1.0, 1.0, vol] for i in range(n)]


def put(c, i, o, h, l, cl):
    c[i][1:5] = [o, h, l, cl]


def test_shock_needs_size_history_volume_and_a_quiet_day():
    c = flat()
    for i in (100, 200, 210, 230):
        put(c, i, 1.0, 1.25, 1.0, 1.25)
    put(c, 300, 1.0, 1.19, 1.0, 1.19)
    assert s.shocks(s.Coin(c), END) == [200, 230]
    assert s.shocks(s.Coin([[*x[:5], 1000.0] for x in c]), END) == []
    assert s.shocks(s.Coin(c), T0 + 280 * H) == [200]


def test_swing_came_back():
    c = flat()
    put(c, 200, 1.0, 1.4, 1.0, 1.05)
    put(c, 250, 1.0, 1.4, 1.0, 1.35)
    assert s.swings(s.Coin(c), END) == [200]


def test_trade_side_cost_funding_and_exit_at_24_hours():
    c = flat()
    put(c, 223, 1.0, 1.0, 0.9, 0.9)          # the 24th candle of a trade entered at 200
    put(c, 224, 0.5, 0.5, 0.5, 0.5)
    k = s.Coin(c, [(T0 + 200 * H, 0.5), (T0 + 201 * H, 0.001), (T0 + 224 * H, 0.001), (T0 + 225 * H, 0.5)])
    assert abs(s.trade(k, 200, -1)["net"] - (0.1 + 0.002 - 0.004)) < 1e-9
    assert abs(s.trade(k, 200, 1)["net"] - (-0.1 - 0.002 - 0.004)) < 1e-9


def test_stop_gap_and_liquidation():
    c = flat()
    put(c, 205, 1.0, 1.2, 1.0, 1.0)
    assert abs(s.trade(s.Coin(c), 200, -1, stop=.15)["net"] + 0.154) < 1e-9
    put(c, 205, 1.3, 1.3, 1.0, 1.0)
    assert abs(s.trade(s.Coin(c), 200, -1, stop=.15)["net"] + 0.304) < 1e-9
    put(c, 205, 1.0, 2.1, 1.0, 1.0)
    r = s.trade(s.Coin(c), 200, -1)
    assert r["net"] == -1.0 and r["liquidated"]


def test_ordinary_times_are_midnights_away_from_shocks():
    c = flat()
    put(c, 200, 1.0, 1.3, 1.0, 1.3)
    got = s.ordinary(s.Coin(c), END)
    assert 192 in got and 216 not in got and 264 not in got and 288 in got


def test_bar():
    comp = [{"t": 0, "net": 0.0}]
    good = [{"t": d * 86400, "net": 0.05 if d % 5 else -0.05} for d in range(60)]
    assert s.judge(good, comp)["met"]
    assert not s.judge(good, [{"t": 0, "net": 0.1}])["met"]
    assert s.judge(good[:39], comp)["reason"] == "too few trades"
    one_day = [{"t": 0 if d else 86400, "net": 0.05 if d else -2.0} for d in range(60)]
    assert not s.judge(one_day, comp)["met"]


def test_up_shock_is_shorted():
    c = flat()
    put(c, 200, 1.0, 1.3, 1.0, 1.3)
    for i in range(201, 400):
        put(c, i, 1.3, 1.3, 1.3, 1.3)
    for i in range(224, 400):
        put(c, i, 1.04, 1.04, 1.04, 1.04)
    f = s.analyse({"X": (c, [])}, END)["families"]["up"]
    assert f["trades"]["n"] == 1 and abs(f["trades"]["mean"] - (0.2 - 0.004)) < 1e-9
