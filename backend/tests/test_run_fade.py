"""The run fade study's rules (docs/reviews/run-fade-study.md), on made-up candles."""
import numpy as np

from research import run_fade as r

H, D = r.HOUR, r.DAY
T0 = r.ts("2025-01-01")
FAR = T0 + 400 * D


def flat(days=80, vol=100_000.0, px=1.0):
    return [[T0 + i * H, px, px, px, px, vol] for i in range(days * 24)]


def level(c, a, b, px):
    for i in range(a, b):
        c[i][1:5] = [px] * 4


def test_run_is_seen_across_hours_and_counted_once():
    c = flat()
    for n in range(10):                                  # +5% an hour: no single 20% hour
        level(c, 300 + n, 300 + n + 1, 1.05 ** (n + 1))
    level(c, 310, len(c), 1.05 ** 10)
    k = r.Coin(c)
    assert r.runs(k, FAR) == [308]                       # 1.05^9 = 1.55
    assert r.runs(k, int(k.t[308]) + H + r.TAIL - 1) == []
    assert r.runs(r.Coin(c[150:]), FAR) == []            # not enough history


def test_group_uses_the_week_before_the_run():
    c = flat(vol=10_000.0)
    level(c, 300, len(c), 1.6)
    for x in c[299:320]:
        x[5] = 50_000_000.0
    k = r.Coin(c)
    assert k.group(r.runs(k, FAR)[0]) == "thin"
    assert r.runs(r.Coin([[*x[:5], 500.0] for x in flat()]), FAR) == []


def test_after_drop():
    c = flat()
    level(c, 300, 330, 1.6)
    level(c, 330, len(c), 1.29)
    k = r.Coin(c)
    assert r.after_drop(k, 300) is None                   # 19.4% below
    level(c, 330, len(c), 1.27)
    assert r.after_drop(r.Coin(c), 300) == 331
    c[300][2] = 2.1                                       # a wick: the run's own hour already closed 20% below
    assert r.after_drop(r.Coin(c), 300) == 301


def test_short_funding_on_value_cost_and_liquidation():
    c = flat()
    level(c, 210, 220, 1.5)
    level(c, 220, len(c), 0.8)
    k = r.Coin(c, [(T0 + 200 * H, .9), (T0 + 212 * H, -.02), (T0 + 230 * H, .01), (T0 + 224 * H + H, .9)])
    x = r.short(k, 200, 1, .004)
    assert abs(x["net"] - (.2 - .03 - .004)) < 1e-9 and not x["liquidated"]
    c[215][2] = 1.98                                      # 98% against, 3% paid
    k = r.Coin(c, [(T0 + 212 * H, -.02)])
    assert r.short(k, 200, 1, .004)["liquidated"] and r.short(k, 200, 1, .004)["net"] == -1.0
    assert abs(r.short(k, 200, 1, .004, .3)["net"] - (-.5 - .004)) < 1e-9     # the stop fills at the open beyond it


def test_ends_with_the_coin_and_gaps_split():
    c = flat()
    level(c, 250, len(c), .5)
    assert abs(r.short(r.Coin(c[:260]), 240, 30, 0.0)["net"] - .5) < 1e-9
    assert [len(x) for x in r.split(c[:100] + c[125:200])] == [100, 75]


def test_ordinary_days_avoid_runs():
    c = flat()
    level(c, 300, len(c), 1.6)
    k = r.Coin(c)
    days = {(int(k.t[i]) - T0) // D for i in r.ordinary(k, FAR)}
    assert 8 in days and 12 in days and 13 not in days and 20 not in days and 21 in days


def test_later_candles_never_change_a_run_or_an_entry():
    rnd = np.random.default_rng(1)
    c = flat()
    p = np.cumprod(1 + rnd.normal(0, .04, len(c)))
    for i, x in enumerate(c):
        x[1:5] = [p[i], p[i] * 1.01, p[i] * .99, p[i]]
    a = r.Coin(c)
    i = r.runs(a, FAR)[0]
    j = r.after_drop(a, i)
    b = r.Coin(c[:(j or i + 170) + 1])
    assert r.runs(b, FAR)[0] == i and r.after_drop(b, i) == j


def test_bar():
    t = [n * 7 * D for n in range(60)]
    good = [.1 if n % 4 else -.1 for n in range(60)]
    assert r.judge(t, good, [0.0], 7)["met"]
    assert not r.judge(t, good, [.2], 7)["met"]
    assert r.judge(t[:39], good[:39], [0.0], 7)["reason"] == "too few trades"
    assert not r.judge([0] * 59 + [7 * D], [.1] * 59 + [-9.0], [-9.0], 7)["met"]
