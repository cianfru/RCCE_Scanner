"""The tracked-wallet checks are off (docs/reviews/wallet-checks-study.md): their lean is noted and changes no signal."""
import itertools

import pytest

import signal_synthesizer as S

LONG = dict(has_hyperlens=True, hl_consensus_trend="BULLISH", hl_consensus_confidence=0.9, hl_consensus_net_ratio=0.9)
SHORT = dict(has_hyperlens=True, hl_consensus_trend="BEARISH", hl_consensus_confidence=0.9, hl_consensus_net_ratio=-0.9)


def row(regime, z, **kw):
    return dict({"symbol": "ETH/USDT", "timeframe": "4h", "regime": regime, "zscore": z, "heat": 30, "confidence": 80,
                 "bmsb_valid": True, "vol_state": "LOW", "vol_scale": 1.0, "divergence": None, "is_absorption": False,
                 "is_climax": False, "floor_confirmed": False}, **kw)


def run(r, fear=30, **wallets):
    return S.synthesize_signal(dict(r), consensus={"consensus": "RISK-ON", "strength": 70},
                               positioning={"funding_regime": "NEUTRAL", "funding_rate": 0.0, "oi_trend": "STABLE"},
                               sentiment={"fear_greed_value": fear}, stablecoin={"trend": "STABLE"}, macro_blocked=False,
                               **wallets)


ROWS = [row(g, z, is_absorption=a) for g, z, a in
        itertools.product(("MARKUP", "ACCUM", "REACC", "CAP", "FLAT"), (-1.5, -0.3, 0.4, 1.5), (False, True))]


@pytest.mark.parametrize("wallets", [LONG, SHORT])
def test_no_signal_moves(wallets):
    assert S.WALLET_CHECKS is False
    seen = set()
    for r, fear in itertools.product(ROWS, (30, 60)):
        a, b = run(r, fear), run(r, fear, **wallets)
        seen.add(a.signal)
        assert (a.signal, a.conditions_met, a.conditions_total, a.effective_conditions, a.weighted_total,
                a.conditions_detail) == (b.signal, b.conditions_met, b.conditions_total, b.effective_conditions,
                                         b.weighted_total, b.conditions_detail)
    assert {"ACCUMULATE", "LIGHT_LONG", "WAIT"} <= seen


def test_the_lean_is_still_noted():
    out = run(row("ACCUM", -0.3), **LONG)
    assert any("Tracked-wallet consensus BULLISH" in w for w in out.warnings) and "wallets=BULLISH" in out.reason


def test_switched_on_it_upgrades_as_before(monkeypatch):
    monkeypatch.setattr(S, "WALLET_CHECKS", True)
    r = row("REACC", -0.3, is_absorption=True)
    assert run(r).signal == "ACCUMULATE"
    out = run(r, **LONG)
    assert (out.signal, out.conditions_total) == ("LIGHT_LONG", run(r).conditions_total + 2)
