"""The arms of the tracked-wallet study put in the reading they say, and nothing else."""
import collections

from backtest import wallet_checks_study as W


def test_live_formula_with_counts():
    assert W.reading_of(0, 0, 100) == W.NEUTRAL
    trend, conf, ratio = W.reading_of(30, 10, 160)
    assert (trend, ratio) == ("BULLISH", 0.5) and abs(conf - 0.25) < 1e-12
    assert W.reading_of(10, 30, 160)[0] == "BEARISH"
    assert W.reading_of(11, 9, 20)[0] == "NEUTRAL"


def test_a_bar_reads_the_last_finished_day():
    day = 20_400
    assert W.last_day(day * 86_400) == day - 1
    assert W.last_day(day * 86_400 + 4 * 3600) == day - 1
    table = {("BTC", day - 1): ("BULLISH", 0.5, 0.5)}
    read = W.reader("rebuilt", table)
    assert read("BTC", day * 86_400)[0] == "BULLISH"
    assert read("BTC", (day + 1) * 86_400) is None and read("DOGE", day * 86_400) is None


def test_noise_is_fixed_even_and_weekly():
    t = 20_400 * 86_400.0
    assert W.noise_reading(0, "BTC", t) == W.noise_reading(0, "BTC", t)
    seen = collections.Counter(W.noise_reading(1, f"C{i}", t)[0] for i in range(3000))
    assert all(850 < n < 1150 for n in seen.values()) and len(seen) == 3


def test_the_arm_replaces_the_reading(monkeypatch):
    import signal_synthesizer as S
    got = {}
    monkeypatch.setattr(S, "synthesize_signal", lambda row, **ctx: got.update(ctx))
    row = {"symbol": "ETH/USDT", "signal_bar_close_time": 20_400 * 86_400}
    W.synthesizer("bull50")(row, has_hyperlens=False, hl_consensus_trend="NEUTRAL", other=1)
    assert got == dict(has_hyperlens=True, hl_consensus_trend="BULLISH", hl_consensus_confidence=0.5,
                       hl_consensus_net_ratio=0.5, other=1)
    W.synthesizer("none")(row, has_hyperlens=True)
    assert got["has_hyperlens"] is False


def test_the_arm_can_stand_in_for_the_function_it_calls(monkeypatch):
    """The lab puts the arm in the module's place: it must still reach the real function, with the checks on."""
    import signal_synthesizer as S
    seen = []
    monkeypatch.setattr(S, "synthesize_signal", lambda row, **ctx: seen.append(S.WALLET_CHECKS))
    arm = W.synthesizer("bull50")
    monkeypatch.setattr(S, "synthesize_signal", arm)
    S.synthesize_signal({"symbol": "ETH/USDT", "signal_bar_close_time": 20_400 * 86_400})
    assert seen == [True] and S.WALLET_CHECKS is False


def test_rebuilt_covers_both_windows():
    from backtest.larsson_study import HOLDOUT, windows
    table = W.rebuilt_readings()
    w = {x["index"]: x for x in windows()}
    lo, hi = w[HOLDOUT - 1]["start_ms"] // 86_400_000 - 1, w[HOLDOUT]["end_ms"] // 86_400_000 - 1
    for coin in W.REBUILT_COINS:
        assert all((coin, d) in table for d in range(lo, hi))
