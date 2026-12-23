"""The candle analog study's rules (docs/reviews/candle-analog-study.md), on made-up candles."""
import numpy as np

from research import candle_analog as a


def walk(n=900, seed=1):
    r = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(r.normal(0, .01, n)))
    o = np.concatenate([[100], c[:-1]])
    return np.stack([o, np.maximum(o, c) * 1.002, np.minimum(o, c) * .998, c], 1)


def test_shape_ignores_price_level_and_size():
    x = walk()
    X, v = a.shapes(x, 10)
    Y, w = a.shapes(np.exp(np.log(x) * 3 + 2), 10)
    assert np.allclose(X[50:], Y[50:], atol=1e-3) and np.allclose(w[50:], 3 * v[50:])
    assert np.isnan(X[9]).all() and abs(X[50, -1]) < 1e-6           # the last close is the zero


def test_a_repeated_stretch_is_the_nearest_match():
    x = walk()
    x[700:711] = x[300:311] * 1.7
    X, _ = a.shapes(x, 10)
    assert a.neighbours(X, 10, np.array([710]), 5)[0, 0] == 310


def test_matches_are_past_and_apart():
    X, _ = a.shapes(walk(), 20)
    for m, row in zip((500, 899), a.neighbours(X, 20, np.array([500, 899]), 15)):
        assert row.min() >= 20 and row.max() <= m - a.GAP
        assert np.diff(np.sort(row)).min() >= 20


def test_changing_the_future_changes_no_match():
    x = walk()
    y = x.copy()
    y[601:] *= 5
    n = [a.neighbours(a.shapes(z, 10)[0], 10, np.array([600]), 20) for z in (x, y)]
    assert (n[0] == n[1]).all()


def test_follow_and_pinball():
    f = a.follow(np.array([1.0, 2.0, 4.0, 4.0]), 2)
    assert np.allclose(f[:2], [np.log(4), np.log(2)]) and np.isnan(f[2:]).all()
    assert np.isclose(a.pinball(0.0, -1.0, 1.0), .2) and np.isclose(a.pinball(2.0, -1.0, 1.0), .3 + .9)


def test_block_p():
    r = np.random.default_rng(3)
    assert a.block_p(r.normal(.5, 1, 1000)) < .001 and a.block_p(r.normal(0, 1, 1000)) > .01
