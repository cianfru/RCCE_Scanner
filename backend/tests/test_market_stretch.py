"""The market as a whole by stretch (market_stretch.py): scores, the average coin, the payload and the daily build."""
import numpy as np
import pytest

import market_stretch as ms

LAST = 20818


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(ms, "_path", lambda: tmp_path / "market_stretch.npz")
    monkeypatch.setattr(ms, "SEED_PATH", tmp_path / "none.json")
    ms.reset()
    yield
    ms.reset()


def world(n=45, days=1000, seed=1):
    r = np.random.default_rng(seed)
    out = {}
    for i in range(n):
        p = 100 * np.exp(np.cumsum(r.normal(0, .03, days)))
        out[f"C{i:02d}USDT"] = {LAST - days + 1 + k: float(v) for k, v in enumerate(p)}
    return out


def test_scores_match_the_engine_on_its_own_window():
    from engines.rcce_engine import _calc_zscore_hybrid
    w = world()
    s = ms.build(w, LAST)
    c = np.array([w["C07USDT"][d] for d in sorted(w["C07USDT"])])
    for back in (0, 150, 399):
        cut = c[:len(c) - back][-600:]                                 # the engine reads the last 600 candles
        assert abs(s["score"][7][-1 - back] - _calc_zscore_hybrid(cut, 200, 300)[-1]) < 1e-5


def test_view_encodes_scores_and_coin_gives_closes():
    w = world()
    w["NEWUSDT"] = {d: 1.0 + (d % 7) / 10 for d in range(LAST - 249, LAST + 1)}      # 250 days: a score, no line before day 300
    w["SHORTUSDT"] = {d: 1.0 for d in range(LAST - 50, LAST + 1)}
    w["DEADUSDT"] = {d: 1.0 for d in range(LAST - 900, LAST - 10)}
    assert ms.update(w, LAST) and ms.last_day() == LAST
    v = ms.view()
    assert v["last"] == LAST and v["first"] == LAST - 399 and "NEW" in v["coins"] and not {"SHORT", "DEAD"} & set(v["coins"])
    k = v["coins"].index("C07")
    s = ms._load()
    got = (ord(v["scores"][k][-1]) - v["zero"]) / 10
    assert abs(got - s["score"][7 if s["names"][7] == "C07USDT" else list(s["names"]).index("C07USDT")][-1]) <= 0.0501
    new = v["scores"][v["coins"].index("NEW")]
    assert len(new) == 400 and new[:349] == "!" * 349 and "!" not in new[349:]
    c = ms.coin("c07")
    assert len(c["closes"]) == 990 and c["first"] == LAST - 989 and abs(c["closes"][-1] / w["C07USDT"][LAST] - 1) < 1e-4
    assert ms.coin("NEW")["first"] == LAST - 249 and ms.coin("NOPE") is None
    assert 0 <= v["below"][-1] <= 100 and 0 <= v["up"][-1] <= 100


def test_kept_on_disk_and_too_few_coins_keep_the_last_build():
    assert ms.view() is None and ms.last_day() is None
    assert ms.update(world(), LAST)
    before = ms.view()
    ms.reset()
    assert ms.view() == before
    assert ms.update(world(n=20), LAST + 1) is False and ms.last_day() == LAST


def test_a_file_with_fewer_days_is_dated_right_and_built_again(monkeypatch):
    w = world()
    monkeypatch.setattr(ms, "PRICE_DAYS", 700)
    assert ms.update(w, LAST) and ms.last_day() == LAST
    monkeypatch.setattr(ms, "PRICE_DAYS", 990)
    c = ms.coin("C07")
    assert ms.last_day() is None and ms.view()["last"] == LAST
    assert c["first"] == LAST - 699 and abs(c["closes"][0] / w["C07USDT"][LAST - 699] - 1) < 1e-4


def test_average_coin_is_the_mean_move_with_bad_data_capped():
    logp = np.zeros((40, 3))
    logp[:, 1] = .01
    logp[0, 1] = .5                                                     # a real spike counts in full
    logp[1, 1] = 5.0                                                    # a x148 day is bad data: held at x3
    logp[:, 2] = logp[:, 1]
    has = np.ones_like(logp, bool)
    m = ms.daily_moves(logp, has)
    assert abs(m[0] - (.5 + np.log(3) + 38 * .01) / 40) < 1e-9 and m[1] == 0
    has[:, 1] = False
    assert ms.daily_moves(logp, has)[0] == 0


def test_average_joins_the_seed_without_a_gap_or_overlap():
    live = {"last": np.array(110), "moves": np.array([.01] * 10)}       # into days 101 to 110
    ms._seed = {"first": 90, "moves": [5] * 14}                         # into days 90 to 103
    a = ms.average(live)
    assert a["first"] == 90 and a["moves"] == [5] * 14 + [100] * 7
    ms._seed = {"first": 50, "moves": [5] * 10}
    assert ms.average(live) == {"first": 101, "moves": [100] * 10}


def test_slope_sign():
    up = ms.slopes(np.arange(310) * .01)
    assert np.isnan(up[298]) and abs(up[299] - .01) < 1e-9 and abs(ms.slopes(-np.arange(310) * .01)[-1] + .01) < 1e-9
