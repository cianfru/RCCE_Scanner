"""The above-typical study's rules (docs/reviews/above-typical-study.md), on made-up markets."""
import numpy as np

from research import above_typical as a

D = a.DAY


def coin(p, first=0, usd=1e6):
    t = np.arange(len(p)) + a.START + first
    return np.column_stack([t * D, p, np.full(len(p), usd)])


def world(n=40, days=700, seed=0):
    r = np.random.default_rng(seed)
    c = {f"C{i:02d}USDT#0": coin(100 * np.exp(np.cumsum(r.normal(0, .03, days))), usd=1e6 + i) for i in range(n)}
    c["BTCUSDT#0"] = coin(100 * np.exp(np.cumsum(r.normal(0, .02, days))), usd=1e9)
    return c


def test_stages_turn_at_three_quarters():
    v = np.array([np.nan, 0, .5, .8, 2.0, 1.3, 1.25, .1, -.2, -1.5, -1.0, -.74, -.1, .2])
    assert list(a.stages(v)) == [-1, -1, -1, 0, 0, 0, 1, 1, 2, 2, 2, 3, 3, 0]
    assert a.episodes(a.stages(v)) == [(0, 3, 5), (1, 6, 7), (2, 8, 10), (3, 11, 12), (0, 13, 13)]


def test_groups_leave_btc_out_and_split_by_score():
    m = a.Market(world())
    t = 600
    g = a.groups(m, t)
    assert len(g["above"]) == len(g["below"]) == 8 and len(g["upper half"]) == 20 and len(g["market"]) == 41
    b = m.names.index("BTCUSDT#0")
    assert b in g["market"] and not any(b in g[k] for k in ("above", "below", "upper half"))
    assert m.z[g["above"], t].min() >= np.delete(m.z[:, t], np.append(g["above"], b)).max()


def test_a_dead_coin_keeps_its_last_price_and_leaves_the_market():
    w = world()
    w["C00USDT#0"] = w["C00USDT#0"][:500]
    m = a.Market(w)
    k = m.names.index("C00USDT#0")
    assert m.member[k, 499] and not m.member[k, 500] and m.close[k, 650] == w["C00USDT#0"][-1, 1]


def test_only_the_most_traded_hundred_count():
    m = a.Market(world(n=130))
    assert m.member[:, 650].sum() == a.TOP and m.member[m.names.index("BTCUSDT#0"), 650] and not m.member[m.names.index("C00USDT#0"), 650]


def test_the_future_never_changes_scores_stages_or_groups():
    w = world(seed=5)
    full, part = a.Market(w), a.Market({k: v[:620] for k, v in w.items()})
    assert np.array_equal(a.stages(full.median)[:620], a.stages(part.median)[:620])
    for t in (300, 450, 619):
        for k in ("above", "below"):
            assert [full.names[i] for i in a.groups(full, t)[k]] == [part.names[i] for i in a.groups(part, t)[k]]


def test_results_are_against_the_market_median():
    m = a.Market(world())
    g = a.groups(m, 300)
    m.close[:, 300:] = 100.0
    m.close[g["above"], 330:] = 110.0
    r = a.results(m, [(3, 300, 309)], "above")
    assert abs(r[3][0][1] - .10) < 1e-12 and r[0] == []
    assert abs(a.results(m, [(3, 300, 335)], "above", end=True)[3][0][1]) >= 0


def test_the_bar():
    n = a.SPLIT - a.START
    r = [(n - 900 + 200 * i, .05 + .01 * (i % 3)) for i in range(10)]
    x = a.judge(r)
    assert x["met"] and x["halves_n"] == [5, 5] and x["better"] == 10
    assert a.judge([(t, -v) for t, v in r])["met"]                                  # worse counts the same way
    assert not a.judge(r[:7])["met"] and not a.judge([(t, v / 5) for t, v in r])["conditions"]["edge"]
    assert not a.judge([(t, v if t < n else -v) for t, v in r])["conditions"]["halves"]
