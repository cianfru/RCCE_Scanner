"""
signal_synthesizer.py
~~~~~~~~~~~~~~~~~~~~~
Cross-engine signal synthesis implementing the RCCE User Guide v2.1
Decision Matrix.

Receives outputs from all three engines (RCCE, Heatmap, Exhaustion) plus
market context (consensus, divergence, BTC dominance) and produces a
final trading signal with human-readable reasoning and warnings.

This module replaces the single-engine signal generation that lived
inside rcce_engine._generate_signal().  The RCCE engine still produces
a ``raw_signal`` for reference, but the scanner pipeline calls
``synthesize_signal()`` here to derive the definitive output.
"""

from __future__ import annotations

import logging
from functools import wraps
from dataclasses import dataclass, field
from typing import List, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Z-score thresholds (must match rcce_engine.py)
# ---------------------------------------------------------------------------

Z_BLOWOFF = 2.0
Z_TRIM = 3.0
Z_TRIM_HARD = 3.5

# Heat thresholds
HEAT_ENTRY_ZONE = 70    # Accumulate only when heat < 70
HEAT_WARNING = 80       # Include warning when heat >= 80
HEAT_BLOCK_STRONG = 85  # Block STRONG_LONG when heat >= 85
HEAT_FORCE_TRIM = 95    # Force TRIM when heat >= 95
# The exit above the weekly band (docs/reviews/band-exit-study.md). "heat" (today): heat >= the force-trim level.
# "band": above the band, band z (band_stretch.py, the row's "band_z") at or above BAND_Z_EXIT instead; below the band,
# in CAP and ACCUM, and wherever band z is unknown, the heat rule as today. Off until the owner approves a change.
TOP_EXIT = "heat"
BAND_Z_EXIT = 1.61      # the stretch-at-tops study's guide for band z
# The top-divergence exit (docs/reviews/top-divergence-exit-study.md): when on, a row whose "top_div_window" is true
# (a top divergence of the TradingView band model on the coin's daily candles within the last 90 completed days,
# band_marks_live.py) exits and takes no new long. On since 9 November 2026, approved by the owner.
DIV_EXIT = True
# Strong long capped at Light long (docs/reviews/strong-long-replay-study.md): when on, a row that would be Strong long
# is Light long, in every path that applies the final eligibility check. On since 9 November 2026, approved by the owner.
STRONG_LONG_CAP = True
# The tracked-wallet checks (docs/reviews/wallet-checks-study.md): when on, two half-weight entry checks, a point more in
# the total, and an upgrade when the wallets lean clearly long. Off: the wallets' lean is still written in the reason and
# the warnings, and changes no signal. Off since 2 January 2027, approved by the owner.
WALLET_CHECKS = False

# Entry rules the rule-lab study varies (docs/reviews/rule-lab-study.md). The defaults are the rules as they
# have always run; the lab sets other values in its own process only.
LIGHT_LONG_MIN = 0.40        # share of the entry checks a Light long needs
MARKUP_ENTRY_Z_MAX = None    # None: Uptrend entries allowed up to the blow-off z; a number lowers that cap
MODERATE_MIXED_OK = True     # False: the plain Uptrend entry needs a risk-on market, a mixed one is not enough
MARKUP_FADE_BLOCK = False    # True: no Uptrend entry while the coin's heat phase is Fading or Exhaustion
MARKUP_STRONG_OK = True      # False: the Uptrend Strong long path gives a Light long (only seen with the cap off)
CROWDED_BLOWOFF_OK = True    # False: the crowded-funding Light long in Uptrend also stops at the blow-off z
ACCUM_STRONG_OK = True       # False: no entry from the Accumulation / Capitulation Strong long path

# Confidence thresholds
CONF_STRONG = 0.60      # Required for STRONG_LONG
CONF_LIGHT = 0.50       # Required for LIGHT_LONG
CONF_ACCUM = 0.40       # Required for ACCUMULATE
CONF_REVIVAL = 0.30     # Required for REVIVAL_SEED
CONF_BLOCK = 0.30       # Below this + BEAR-DIV -> NO_LONG

# Fear & Greed thresholds
FNG_FEAR = 40           # Below this = Fear territory (entries allowed for ACCUMULATE)
FNG_GREED = 70          # Above this = Greed (dampens entries)
FNG_EXTREME_GREED = 80  # Above this = aggressive TRIM

# CoinGlass condition weight (0.75 = confirmation, not primary)
CG_CONDITION_WEIGHT = 0.75
# Smart money LSR threshold — pros not heavily short
SMART_MONEY_LSR_OK = 0.85

# HyperLens smart money consensus weight (0.5 = supplemental signal)
HL_CONDITION_WEIGHT = 0.5
# Minimum confidence for HL consensus to count as a condition
HL_CONFIDENCE_THRESHOLD = 0.15

# ---------------------------------------------------------------------------
# Output container
# ---------------------------------------------------------------------------

@dataclass
class SynthesizedSignal:
    """Result of the signal synthesis process."""
    signal: str = "WAIT"
    raw_signal: str = "WAIT"
    reason: str = ""
    warnings: list = field(default_factory=list)
    conditions_met: int = 0
    effective_conditions: float = 0.0  # Weighted score post-boost/penalty
    weighted_total: float = 9.0
    evidence_coverage: float = 0.0
    strong_long_blockers: list = field(default_factory=list)
    entry_blocked: bool = False
    conditions_total: int = 9  # Unweighted checklist denominator
    conditions_detail: list = field(default_factory=list)  # [{name, label, desc, met}]
    vol_scale: float = 1.0


# Signal conviction score — computed from the synth result, not a field.
# Positive = bullish conviction, negative = bearish, zero = no signal.
# Magnitude reflects the strength of the weighted condition score (-100..+100).
_BULL_SIGNALS = {"STRONG_LONG", "LIGHT_LONG", "ACCUMULATE", "REVIVAL_SEED", "REVIVAL_SEED_CONFIRMED"}
_BEAR_SIGNALS = {"TRIM", "TRIM_HARD", "RISK_OFF", "NO_LONG", "LIGHT_SHORT"}

# Signal-specific magnitude ceiling — STRONG signals push closer to the limit,
# LIGHT signals cap at a more moderate value.
_SIGNAL_SCORE_CEILING = {
    "STRONG_LONG": 100, "LIGHT_LONG": 70, "ACCUMULATE": 50,
    "REVIVAL_SEED": 40, "REVIVAL_SEED_CONFIRMED": 55,
    "LIGHT_SHORT": -70,
    "TRIM": -60, "TRIM_HARD": -85, "RISK_OFF": -100, "NO_LONG": -50,
}


def compute_signal_score(
    signal: str,
    effective_conditions: float,
    conditions_total: float,
) -> int:
    """Compute a signed conviction score (-100..+100) from a synth result.

    Positive = bullish, negative = bearish, 0 = WAIT / unknown.

    Pass weighted_total as the denominator, not the raw checklist count.
    The score combines the signal direction (sign) with the weighted
    condition fill rate (magnitude), capped at a per-signal ceiling so
    LIGHT_LONG never outranks STRONG_LONG etc.
    """
    if signal in ("WAIT",) or not signal:
        return 0
    if conditions_total <= 0:
        return 0
    fill_pct = max(0.0, min(1.0, effective_conditions / float(conditions_total)))
    ceiling = _SIGNAL_SCORE_CEILING.get(signal)
    if ceiling is None:
        return 0
    # Scale fill_pct against the absolute ceiling, preserve sign
    magnitude = abs(ceiling) * fill_pct
    if ceiling < 0:
        return int(round(-magnitude))
    return int(round(magnitude))


# ---------------------------------------------------------------------------
# CVD + Spot modifier helper
# ---------------------------------------------------------------------------

def _apply_cvd_modifiers(
    out: "SynthesizedSignal",
    cvd_trend: str,
    cvd_divergence: bool,
    spot_dominance: str,
    long_short_ratio: float,
    liquidation_24h_usd: float,
    top_trader_lsr: float = 1.0,
) -> "SynthesizedSignal":
    """Apply CVD and spot data modifiers to an already-determined signal.

    These are supplemental and additive — they upgrade or downgrade signals
    that were computed by the main decision logic.  Hard exit signals
    (TRIM, TRIM_HARD, RISK_OFF, NO_LONG, LIGHT_SHORT) are never touched.
    """
    _hard_exits = {"TRIM", "TRIM_HARD", "RISK_OFF", "NO_LONG", "LIGHT_SHORT"}
    _adverse    = {"TRIM", "TRIM_HARD", "RISK_OFF", "NO_LONG"}
    signal = out.signal

    # Never modify hard exits or WAIT coming from a blocked/climax path
    if signal in _hard_exits:
        return out

    cvd_reasons: list = []
    extra_warnings: list = []

    # 1. ACCUMULATE → LIGHT_LONG upgrade when CVD confirms + spot-led demand
    if (signal == "ACCUMULATE"
            and cvd_trend == "BULLISH"
            and spot_dominance == "SPOT_LED"):
        signal = "LIGHT_LONG"
        cvd_reasons.append("cvd_bullish+spot_led→upgrade")

    # 2. WAIT → ACCUMULATE when CVD is bullish + LSR shows crowded shorts (squeeze setup)
    elif (signal == "WAIT"
            and cvd_trend == "BULLISH"
            and long_short_ratio < 0.85):   # more shorts than longs
        signal = "ACCUMULATE"
        cvd_reasons.append("cvd_bullish+crowded_short→accum")

    # 3. LIGHT_LONG → STRONG_LONG when CVD confirms + spot dominance confirms
    elif (signal == "LIGHT_LONG"
            and cvd_trend == "BULLISH"
            and spot_dominance == "SPOT_LED"):
        signal = "STRONG_LONG"
        cvd_reasons.append("cvd+spot_led→strong")

    # 4. CVD BEARISH divergence → warning only (no signal downgrade)
    #    Previously hard-downgraded STRONG→TRIM and LIGHT→WAIT, but a single
    #    CVD reading shouldn't override 10+ confirming conditions.  The warning
    #    surfaces in the UI so the user can decide.
    if (cvd_divergence
            and cvd_trend == "BEARISH"
            and signal in ("STRONG_LONG", "LIGHT_LONG")):
        extra_warnings.append("CVD bearish divergence — monitor for distribution")

    # 5. Extreme liquidations + entry signal = high conviction (capitulation complete)
    # If liq > $50M in 24h and we have a bullish signal, that's a washout floor
    if (liquidation_24h_usd > 50_000_000
            and signal in ("ACCUMULATE", "REVIVAL_SEED", "WAIT")
            and cvd_trend == "BULLISH"):
        signal = "ACCUMULATE" if signal == "WAIT" else signal
        cvd_reasons.append(f"liq_washout+cvd_bull(${liquidation_24h_usd/1e6:.0f}M)")

    # 6. Smart money LSR — extreme short positioning only (< 0.7)
    # Mild short skew (< 0.85) is now handled by condition #13.
    # This modifier only fires for *extreme* pro short bias → hard downgrade.
    if top_trader_lsr != 1.0:
        if top_trader_lsr < 0.7 and signal in ("STRONG_LONG", "LIGHT_LONG"):
            signal = "LIGHT_LONG" if signal == "STRONG_LONG" else "ACCUMULATE"
            extra_warnings.append(f"top_trader_heavy_short(lsr={top_trader_lsr:.2f})→downgrade")
        if top_trader_lsr > 1.5 and signal not in _adverse:
            extra_warnings.append(f"top_trader_long(lsr={top_trader_lsr:.2f})")

    # Informational warnings (no signal change)
    if spot_dominance == "SPOT_LED" and signal not in _adverse:
        extra_warnings.append("spot_led_demand")
    if long_short_ratio < 0.8:
        extra_warnings.append(f"crowded_short(lsr={long_short_ratio:.2f})")

    if cvd_reasons:
        out.reason = out.reason + " [cvd:" + ", ".join(cvd_reasons) + "]"

    out.signal = signal
    out.warnings = out.warnings + extra_warnings
    return out


# ---------------------------------------------------------------------------
# Main synthesis function
# ---------------------------------------------------------------------------

def _synthesize_signal(
    result: dict,
    consensus: dict,
    global_metrics: Optional[dict] = None,
    positioning: Optional[dict] = None,
    sentiment: Optional[dict] = None,
    stablecoin: Optional[dict] = None,
    macro_blocked: Optional[bool] = None,
    prev_heat: Optional[int] = None,
    bmsb_valid: Optional[bool] = None,
    cvd_trend: str = "NEUTRAL",
    cvd_divergence: bool = False,
    spot_dominance: str = "NEUTRAL",
    long_short_ratio: float = 1.0,
    liquidation_24h_usd: float = 0.0,
    # Macro data (CoinGlass)
    etf_flow_usd: float = 0.0,
    cb_premium: float = 0.0,
    has_coinglass: bool = False,
    # HyperLens smart money consensus
    hl_consensus_trend: str = "NEUTRAL",
    hl_consensus_confidence: float = 0.0,
    hl_consensus_net_ratio: float = 0.0,
    has_hyperlens: bool = False,
) -> SynthesizedSignal:
    """Produce the final trading signal from all available data.

    Parameters
    ----------
    result : dict
        Merged symbol result dict containing fields from all 3 engines.
    consensus : dict
        Market-wide consensus: {"consensus": str, "strength": float}.
    global_metrics : dict or None
        BTC dominance etc from market_data module.
    positioning : dict or None
        Positioning data (funding_regime, oi_trend, etc.).
    sentiment : dict or None
        Fear & Greed Index data.
    stablecoin : dict or None
        Stablecoin supply data (trend, change_7d_pct).

    Returns
    -------
    SynthesizedSignal
    """
    # Unpack fields with safe defaults
    regime = result.get("regime", "FLAT").upper()
    raw_signal = result.get("raw_signal", "WAIT")
    z = result.get("zscore", 0.0)
    confidence = result.get("confidence", 0.0) / 100.0  # HMM outputs 0-100, normalize to 0-1 for thresholds

    # Regime instability — scanner sets this when the coin has flipped
    # regime ≥3 times in 7 days. Choppy regimes are noise, not trend,
    # and STRONG_LONG in unstable regimes performs poorly. Demote to LIGHT_LONG.
    regime_unstable = bool(result.get("regime_unstable", False))
    regime_changes_7d = int(result.get("regime_changes_7d", 0) or 0)
    vol_state = result.get("vol_state", "MID")
    vol_low = vol_state == "LOW"
    vol_high = vol_state == "HIGH"
    heat = result.get("heat", 0)
    heat_phase = result.get("heat_phase", "Neutral")
    is_climax = result.get("is_climax", False)
    is_absorption = result.get("is_absorption", False)
    floor_confirmed = result.get("floor_confirmed", False)
    divergence = result.get("divergence")
    exhaustion_state = result.get("exhaustion_state", "NEUTRAL")

    mkt_consensus = consensus.get("consensus", "MIXED")

    # Unpack new data layers
    funding_regime = (positioning or {}).get("funding_regime", "NEUTRAL")
    oi_trend = (positioning or {}).get("oi_trend", "UNKNOWN")
    funding_rate = (positioning or {}).get("funding_rate", 0.0)
    top_trader_lsr = (positioning or {}).get("top_trader_lsr", 1.0)

    # None when the index is unavailable: never stand in a neutral 50 for a missing reading.
    fear_greed = (sentiment or {}).get("fear_greed_value")
    fg_known = fear_greed is not None

    stable_trend = (stablecoin or {}).get("trend", "STABLE")

    # ── Dynamic Z-score thresholds (Feature A) ──
    vs = result.get("vol_scale", 1.0)
    z_trim = Z_TRIM * vs
    z_trim_hard = Z_TRIM_HARD * vs
    z_blowoff = Z_BLOWOFF * vs
    markup_z_max = z_blowoff if MARKUP_ENTRY_Z_MAX is None else min(z_blowoff, MARKUP_ENTRY_Z_MAX * vs)
    # The crowded-funding Light long has never had an upper z bound; it gets one only from a switch.
    crowded_z_max = (markup_z_max if (MARKUP_ENTRY_Z_MAX is not None or not CROWDED_BLOWOFF_OK) else float("inf"))
    markup_fade_blocked = (MARKUP_FADE_BLOCK and regime == "MARKUP"
                           and result.get("heat_phase", "Neutral") in ("Fading", "Exhaustion"))

    # ── Regime-adaptive heat thresholds (Feature B) ──
    # BLOWOFF: overextension is more dangerous → tighter thresholds
    # CAP/ACCUM: at bottoms, heat is irrelevant → disabled
    if regime == "BLOWOFF":
        heat_force = 85
        heat_block = 75
    elif regime in ("CAP", "ACCUM"):
        heat_force = 100      # never force-trim at bottoms
        heat_block = 100
    else:
        heat_force = HEAT_FORCE_TRIM
        heat_block = HEAT_BLOCK_STRONG

    if bmsb_valid is None:
        bmsb_valid = result.get("bmsb_valid", bool(result.get("bmsb_mid", 0)))
    if macro_blocked is None:
        macro_blocked = not bmsb_valid or result.get("heat_direction", 0) < 0
    if prev_heat is None:
        prev_heat = result.get("previous_heat")

    out = SynthesizedSignal(raw_signal=raw_signal)
    # Cool-off after a spike (docs/reviews/after-the-spike-study.md): no new longs while the
    # last spike is still unwinding. Exits are unaffected.
    cooling = bool((result.get("cool_off") or {}).get("active"))
    out.entry_blocked = bool(macro_blocked or is_climax or result.get("engine_errors") or cooling)
    reasons: list = []
    warnings: list = []

    # -----------------------------------------------------------------------
    # CONDITION CHECKLIST (computed for ALL symbols before exit/entry rules)
    #
    # Core conditions (weight 1.0 each, max 10 pts):
    #   10 engine + macro booleans that determine STRONG_LONG eligibility.
    #
    # CoinGlass conditions (weight 0.75 each, max 3 pts):
    #   4 confirmation signals from CoinGlass.  Only scored when the symbol
    #   has CoinGlass data (CEX-listed); HL-native tokens are scored out
    #   of 10 only, keeping the comparison fair.
    # -----------------------------------------------------------------------

    # -- Core conditions (weight 1.0) --
    # NOTE: RCCE regime probability (formerly "confidence") is no longer a
    # condition gate.  It measured HMM classification certainty, not trade
    # conviction — a coin can have 14/16 conditions met but fail the gate
    # because z-score sits near a regime boundary.  Trade conviction is now
    # the weighted conditions score itself.  Regime probability is still used
    # downstream for entry-specific gates (ACCUM > 40%, REVIVAL > 30%).
    cond_bullish_regime = regime in ("MARKUP", "ACCUM")
    cond_consensus = mkt_consensus in ("RISK-ON", "ACCUMULATION")
    cond_z_range = -0.5 <= z <= 2.5
    cond_no_bear_div = divergence != "BEAR-DIV"
    cond_heat_ok = heat < heat_block
    cond_no_climax = not is_climax
    cond_funding_ok = bool(positioning and positioning.get("funding_regime") is not None) and funding_regime != "CROWDED_LONG"
    cond_not_greedy = fg_known and fear_greed < FNG_GREED
    cond_liquidity_ok = bool(stablecoin and stablecoin.get("trend") is not None) and stable_trend != "CONTRACTING"

    core_conditions = [
        cond_bullish_regime, cond_consensus, cond_z_range,
        cond_no_bear_div, cond_heat_ok, cond_no_climax,
        cond_funding_ok, cond_not_greedy, cond_liquidity_ok,
    ]
    core_met = sum(core_conditions)

    _CORE_NAMES = [
        ("bullish_regime", "Regime",      "Uptrend or Accumulation", "core"),
        ("consensus",      "Consensus",   "RISK-ON or ACCUMULATION", "core"),
        ("z_range",        "Z-Score",     "-0.5 to 2.5",             "core"),
        ("no_bear_div",    "No Bear Div", "No bearish divergence",   "core"),
        ("heat_ok",        "Heat OK",     f"< {heat_block}",         "core"),
        ("no_climax",      "No Climax",   "No exhaustion climax",    "core"),
        ("funding_ok",     "Funding OK",  "Not crowded long",        "core"),
        ("not_greedy",     "Not Greedy",  f"F&G < {FNG_GREED}",     "core"),
        ("liquidity_ok",   "Liquidity",   "Stables not contracting", "core"),
    ]

    # -- CoinGlass conditions (weight 0.75, only when data available) --
    cond_oi_confirms = oi_trend in ("BUILDING", "STABLE") if regime in ("MARKUP", "ACCUM", "REACC") else oi_trend in ("LIQUIDATING", "SQUEEZE")
    cond_cvd_confirms = cvd_trend == "BULLISH"  # Neutral is not positive evidence.
    cond_smart_money = top_trader_lsr != 1.0 and top_trader_lsr >= SMART_MONEY_LSR_OK  # 1.0 is a missing-data sentinel.
    cond_macro_tailwind = etf_flow_usd > 0 or cb_premium > 0

    cg_conditions = [cond_oi_confirms, cond_cvd_confirms, cond_smart_money, cond_macro_tailwind]
    cg_met = sum(cg_conditions)

    _CG_NAMES = [
        ("oi_confirms",      "OI Confirms",     f"OI {oi_trend}",                        "coinglass"),
        ("cvd_confirms",     "CVD Confirms",    f"CVD {cvd_trend}",                      "coinglass"),
        ("smart_money_ok",   "Top-trader L/S",  f"LSR {top_trader_lsr:.2f} >= {SMART_MONEY_LSR_OK}", "coinglass"),
        ("macro_tailwind",   "Macro Tailwind",  f"ETF ${etf_flow_usd/1e6:+.0f}M CB {cb_premium*100:+.2f}%", "coinglass"),
    ]

    # -- HyperLens conditions (weight 0.5, only when data available and WALLET_CHECKS is on) --
    wallet_checks = WALLET_CHECKS and has_hyperlens
    # HL whale consensus: are the tracked 500 wallets aligned with this signal?
    cond_hl_aligned = (
        hl_consensus_trend == "BULLISH" and hl_consensus_confidence >= HL_CONFIDENCE_THRESHOLD
    ) if has_hyperlens else False
    cond_hl_not_counter = (
        hl_consensus_trend != "BEARISH" or hl_consensus_confidence < HL_CONFIDENCE_THRESHOLD
    ) if has_hyperlens else True

    hl_conditions = [cond_hl_aligned, cond_hl_not_counter]
    hl_met = sum(hl_conditions)

    _HL_NAMES = [
        ("hl_whale_aligned",  "Tracked wallets aligned",     f"Tracked wallets {str(hl_consensus_trend).lower()}, strength {hl_consensus_confidence * 100:.0f}", "hyperlens"),
        ("hl_not_counter",    "Tracked wallets not bearish", f"Wallet-count balance {hl_consensus_net_ratio:+.2f}",   "hyperlens"),
    ]

    # Weighted scoring: core (1.0) + CoinGlass (0.75 each) + HyperLens (0.5 each)
    # Core max is now 9 (confidence gate removed)
    core_score = float(core_met)  # max 9.0
    if has_coinglass:
        cg_score = float(cg_met) * CG_CONDITION_WEIGHT  # max 3.0
        total_max = 9.0 + 4 * CG_CONDITION_WEIGHT        # 12.0
    else:
        cg_score = 0.0
        total_max = 9.0

    if wallet_checks:
        hl_score = float(hl_met) * HL_CONDITION_WEIGHT  # max 1.0
        total_max += 2 * HL_CONDITION_WEIGHT             # +1.0
    else:
        hl_score = 0.0

    weighted_score = core_score + cg_score + hl_score
    score_pct = weighted_score / total_max if total_max > 0 else 0.0

    # For backward compat: conditions_met / conditions_total as integers
    if has_coinglass and wallet_checks:
        conditions_met = core_met + cg_met + hl_met
        conditions_total = 15
    elif has_coinglass:
        conditions_met = core_met + cg_met
        conditions_total = 13
    elif wallet_checks:
        conditions_met = core_met + hl_met
        conditions_total = 11
    else:
        conditions_met = core_met
        conditions_total = 9

    out.weighted_total = total_max
    out.conditions_met = conditions_met
    out.conditions_total = conditions_total

    # Build conditions_detail with group tag
    out.conditions_detail = [
        {"name": n, "label": l, "desc": d, "met": bool(c), "group": g}
        for (n, l, d, g), c in zip(_CORE_NAMES, core_conditions)
    ]
    if has_coinglass:
        out.conditions_detail += [
            {"name": n, "label": l, "desc": d, "met": bool(c), "group": g}
            for (n, l, d, g), c in zip(_CG_NAMES, cg_conditions)
        ]
    if wallet_checks:
        out.conditions_detail += [
            {"name": n, "label": l, "desc": d, "met": bool(c), "group": g}
            for (n, l, d, g), c in zip(_HL_NAMES, hl_conditions)
        ]

    # Unknown evidence is visible and never earns a confirmation point.
    availability = {
        "funding_ok": bool(positioning and positioning.get("funding_regime") is not None),
        "not_greedy": bool(sentiment and sentiment.get("fear_greed_value") is not None),
        "liquidity_ok": bool(stablecoin and stablecoin.get("trend") is not None),
        "oi_confirms": oi_trend != "UNKNOWN",
        "cvd_confirms": cvd_trend in ("BULLISH", "BEARISH"),
        # Providers use 1.0 as the missing-data sentinel; conservatively leave it unknown.
        "smart_money_ok": top_trader_lsr != 1.0,
        "macro_tailwind": etf_flow_usd != 0 or cb_premium != 0,
    }
    for condition in out.conditions_detail:
        condition["available"] = availability.get(condition["name"], True)
        condition["status"] = ("unknown" if not condition["available"]
                               else "pass" if condition["met"] else "fail")
        if not condition["available"]:
            condition["met"] = False
    out.evidence_coverage = sum(c["available"] for c in out.conditions_detail) / conditions_total

    # ── Feature B: Regime-specific boosters & penalties ──
    effective = weighted_score
    boost_reasons: list = []

    # Exhaustion engine boosters — floor/absorption are strong bottom signals
    if regime in ("CAP", "ACCUM"):
        if floor_confirmed:
            effective += 2
            boost_reasons.append("+2 floor boost")
        if is_absorption:
            effective += 1
            boost_reasons.append("+1 absorption boost")

    # Heat phase penalty — fading momentum in MARKUP is a warning
    if regime == "MARKUP" and heat_phase in ("Fading", "Exhaustion"):
        effective -= 1
        boost_reasons.append(f"-1 heat {heat_phase.lower()}")

    out.effective_conditions = effective
    # Carry mandatory caps through CVD/whale upgrades and later agent filters.
    if regime_unstable:
        out.strong_long_blockers.append("unstable regime")
    if heat >= heat_block:
        out.strong_long_blockers.append("heat above strong-entry limit")
    if funding_regime == "CROWDED_LONG":
        out.strong_long_blockers.append("crowded long funding")
    if divergence == "BEAR-DIV":
        out.strong_long_blockers.append("bearish divergence")
    if any(not c["available"] for c in out.conditions_detail if c["group"] == "core"):
        out.strong_long_blockers.append("core context unavailable")
    if regime == "MARKUP" and not (effective / total_max >= 0.85 and 0 < z < 1.0):
        out.strong_long_blockers.append("MARKUP outside strict entry band")
    out.vol_scale = vs

    # Helper: build human-readable reason string
    def _reason_parts() -> list:
        parts = [regime]
        parts.append(f"z={z:.2f}")
        parts.append(f"conf={confidence*100:.0f}%")
        parts.append(f"consensus={mkt_consensus}")
        if heat > 0:
            parts.append(f"heat={heat}")
        if divergence:
            parts.append(f"div={divergence}")
        if funding_regime != "NEUTRAL":
            parts.append(f"funding={funding_regime}")
        if oi_trend not in ("UNKNOWN", "STABLE"):
            parts.append(f"OI={oi_trend}")
        if vs != 1.0:
            parts.append(f"vs={vs:.2f}")
        if has_hyperlens and hl_consensus_trend != "NEUTRAL":
            parts.append(f"wallets={hl_consensus_trend}({hl_consensus_confidence:.0%})")
        if boost_reasons:
            parts.append("[" + ", ".join(boost_reasons) + "]")
        return parts

    # -----------------------------------------------------------------------
    # STEP 1: EXIT RULES (highest priority — any single trigger fires)
    # -----------------------------------------------------------------------

    # 1. The top-divergence exit, behind its switch (off): out while a top divergence is recent.
    if DIV_EXIT and result.get("top_div_window"):
        out.signal = "TRIM"
        out.reason = "Top divergence on the daily chart (a new 1-year high, less stretched, after Overheated)"
        out.warnings = ["Top divergence within its window — forced exit"]
        return out

    # 1a. Heat force-trim (extreme overextension, regime-adaptive); above the band, band z instead when TOP_EXIT is "band"
    band_z = result.get("band_z")
    if (TOP_EXIT == "band" and band_z is not None and result.get("heat_direction", 0) >= 0
            and regime not in ("CAP", "ACCUM")):
        if band_z >= BAND_Z_EXIT:
            out.signal = "TRIM"
            out.reason = f"Band z={band_z:.2f} >= {BAND_Z_EXIT} (stretched above the weekly band)"
            out.warnings = [f"Band z at {band_z:.2f} above the weekly band — forced exit"]
            return out
    elif heat >= heat_force:
        # Heat measures distance from the weekly BMSB in either direction. Above the
        # band this is overextension; far below it the same rule acts as a crash exit.
        # Both behaviours are part of the backtested strategy; only the wording differs.
        below = result.get("heat_direction", 0) < 0
        out.signal = "TRIM"
        out.reason = (f"Heat={heat} >= {heat_force} (far below the weekly band)" if below
                      else f"Heat={heat} >= {heat_force} (extreme overextension)")
        out.warnings = [f"Heat at {heat}/100 {'below' if below else 'above'} the weekly band — forced exit"]
        return out

    # 1b. BLOWOFF exits (dynamic z-thresholds scaled by vol_scale)
    # (Absorption-as-entry moved to Step 2, gated by regime/consensus/heat)
    if regime == "BLOWOFF":
        if z > z_trim_hard:
            out.signal = "TRIM_HARD"
            out.reason = f"BLOWOFF + z={z:.2f} > {z_trim_hard:.2f}"
            return out
        if z > z_trim:
            out.signal = "TRIM"
            out.reason = f"BLOWOFF + z={z:.2f} > {z_trim:.2f}"
            return out
        # BLOWOFF with moderate z — warn but allow entry evaluation
        warnings.append(f"BLOWOFF regime (z={z:.2f}) — monitor for escalation")

    # 1d. MARKDOWN + RISK-OFF -> RISK_OFF
    # When macro_blocked, skip RISK_OFF (no longs to exit) — fall through
    # to 1g for LIGHT_SHORT evaluation instead.
    if regime == "MARKDOWN" and mkt_consensus == "RISK-OFF" and not macro_blocked:
        out.signal = "RISK_OFF"
        out.reason = f"MARKDOWN + consensus RISK-OFF"
        return out

    # 1e. BEAR-DIV severity scoring
    if divergence == "BEAR-DIV":
        if confidence < CONF_LIGHT:
            # Low confidence + BEAR-DIV → exit
            out.signal = "NO_LONG"
            out.reason = f"BEAR-DIV + confidence={confidence*100:.0f}% < {CONF_LIGHT*100:.0f}%"
            out.warnings = ["Bearish divergence with weak confidence — exit"]
            return out
        # High confidence + BEAR-DIV → warn, block STRONG_LONG but allow LIGHT_LONG
        warnings.append(f"BEAR-DIV active (conf={confidence*100:.0f}%) — STRONG_LONG blocked")

    # 1f. EUPHORIA consensus + high z -> NO_LONG
    if mkt_consensus == "EUPHORIA" and z > z_blowoff:
        out.signal = "NO_LONG"
        out.reason = f"Consensus EUPHORIA + z={z:.2f} > {z_blowoff:.2f}"
        out.warnings = ["Market in euphoria with extended z-score"]
        return out

    # 1g. MARKDOWN without macro_blocked — WAIT (no entries in downtrend)
    if regime == "MARKDOWN" and not macro_blocked:
        out.signal = "WAIT"
        out.reason = f"MARKDOWN regime (consensus={mkt_consensus})"
        if divergence == "BULL-DIV":
            warnings.append("Bullish divergence in MARKDOWN — watch for reversal")
        out.warnings = warnings
        return out

    # 1h. Exhaustion climax -> block entries
    if is_climax:
        out.signal = "WAIT"
        out.reason = "Exhaustion climax detected — entries blocked"
        out.warnings = ["Climactic selling/buying volume — wait for resolution"]
        return out

    # 1i. Macro blocked — LIGHT_SHORT for failed rallies, WAIT otherwise
    # Fires across ALL regimes: the RCCE engine reclassifies bear rallies
    # as MARKUP/REACC before z/heat reach short-entry levels, so we use
    # the BMSB macro filter as the bear market confirmation and z/heat/stall
    # to identify rally exhaustion points.
    if macro_blocked:
        # No BMSB data at all → always WAIT (no shorts either without BMSB)
        if not bmsb_valid:
            out.signal = "WAIT"
            out.reason = f"BMSB data unavailable (weekly history too short or inconsistent with price) — {regime} regime, all entries blocked"
            out.warnings = warnings + ["No BMSB data — token too new, weekly history too short, or weekly bars inconsistent with price"]
            return out
        if (0.3 <= z <= 1.2
                and heat >= 20
                and prev_heat is not None
                and heat <= prev_heat          # rally momentum stalling
                and divergence != "BULL-DIV"
                and funding_regime != "CROWDED_SHORT"
                and confidence > 0.30):
            out.signal = "LIGHT_SHORT"
            out.reason = " + ".join(_reason_parts()) + " [macro blocked bear rally short]"
            out.warnings = warnings
            return out
        out.signal = "WAIT"
        out.reason = f"Macro blocked (BMSB bearish) — {regime} regime, long entries blocked"
        out.warnings = warnings
        return out

    # -----------------------------------------------------------------------
    # STEP 2: ENTRY RULES (evaluated by signal strength)
    # -----------------------------------------------------------------------

    # Collect warnings
    if divergence == "BEAR-DIV":
        warnings.append("BEAR-DIV: BTC diverging bearishly")
    if divergence == "BULL-DIV":
        warnings.append("BULL-DIV: potential bottom forming")
    if heat >= HEAT_WARNING:
        warnings.append(f"Heat at {heat}/100 — approaching overextension")
    if floor_confirmed:
        warnings.append("Floor confirmed — downside support detected")
    if is_absorption:
        warnings.append("Absorption detected — accumulation underway")
    if mkt_consensus == "EUPHORIA":
        warnings.append("Market consensus: EUPHORIA — elevated risk")
    # Positioning warnings
    if funding_regime == "CROWDED_LONG":
        warnings.append(f"Crowded long funding ({funding_rate*100:.3f}%/hr) — squeeze risk")
    elif funding_regime == "CROWDED_SHORT":
        warnings.append(f"Crowded short funding ({funding_rate*100:.3f}%/hr) — rally fuel")
    if oi_trend == "SQUEEZE":
        warnings.append("OI declining while price rising — short squeeze, may not sustain")
    elif oi_trend == "LIQUIDATING":
        warnings.append("OI declining with price — long liquidation cascade")
    # F&G removed from per-coin warnings — it's market-wide, not per-coin.
    # Shown in MarketContext strip instead. Still used as condition #9 (Not Greedy).
    # Stablecoin warnings
    if stable_trend == "CONTRACTING":
        warnings.append("Stablecoin supply contracting — reduced market liquidity")
    # HyperLens warnings
    # The trend is weighted mostly by position size; the net ratio counts wallets.
    # Say which is which so "BEARISH" next to a positive wallet ratio is not a contradiction.
    def _whale_note(trend):
        lean = "long" if hl_consensus_net_ratio > 0 else "short" if hl_consensus_net_ratio < 0 else "even"
        return (f"Tracked-wallet consensus {trend} by position size (conviction {hl_consensus_confidence:.0%}); "
                f"wallet count leans {lean} ({hl_consensus_net_ratio:+.2f})")
    if has_hyperlens and hl_consensus_confidence >= HL_CONFIDENCE_THRESHOLD:
        if hl_consensus_trend == "BULLISH":
            warnings.append(_whale_note("BULLISH"))
        elif hl_consensus_trend == "BEARISH":
            warnings.append(_whale_note("BEARISH"))

    def _apply_hl_modifiers(out):
        """Apply HyperLens whale consensus modifiers after CVD modifiers."""
        if not has_hyperlens or hl_consensus_confidence < HL_CONFIDENCE_THRESHOLD:
            return out

        _hard_exits = {"TRIM", "TRIM_HARD", "RISK_OFF", "NO_LONG", "LIGHT_SHORT"}
        if out.signal in _hard_exits:
            return out

        # Whale BULLISH + entry signal → upgrade one step (only with WALLET_CHECKS on)
        if (WALLET_CHECKS and hl_consensus_trend == "BULLISH"
                and hl_consensus_confidence >= 0.30
                and hl_consensus_net_ratio > 0.2):
            if out.signal == "ACCUMULATE":
                out.signal = "LIGHT_LONG"
                out.reason += " [tracked_wallets_bullish→upgrade]"
            elif out.signal == "WAIT" and hl_consensus_confidence >= 0.40:
                out.signal = "ACCUMULATE"
                out.reason += " [tracked_wallets_loading→accum]"

        # Whale BEARISH + entry signal → add warning (don't hard downgrade,
        # same philosophy as CVD bearish divergence)
        if (hl_consensus_trend == "BEARISH"
                and hl_consensus_confidence >= 0.30
                and out.signal in ("STRONG_LONG", "LIGHT_LONG")):
            out.warnings = out.warnings + [f"TRACKED-WALLET DIVERGENCE: signal {out.signal} but tracked wallets BEARISH ({hl_consensus_confidence:.0%})"]

        return out

    def _cvd_return():
        """Shorthand: apply CVD + HL modifiers and return out."""
        result = _apply_cvd_modifiers(
            out, cvd_trend, cvd_divergence, spot_dominance,
            long_short_ratio, liquidation_24h_usd, top_trader_lsr,
        )
        return _apply_hl_modifiers(result)

    # --- STRONG_LONG: regime-aware thresholds (backtest-driven) ---
    # Live scorecard shows STRONG_LONG in MARKUP has 40.7% WR (n=59) vs
    # 68.4% WR in ACCUM (n=38). Tightening MARKUP requirements:
    #   - MARKUP: 85% weighted score, z in (0, 1.0) — must be early in trend
    #   - ACCUM/CAP: 75% weighted score (unchanged — this is where alpha lives)
    # HL-native coins (total_max == 10): raise to 80% (8/10) since they
    # have fewer condition checks (no CoinGlass).
    eff_pct = effective / total_max if total_max > 0 else 0.0
    is_hl_only = not has_coinglass
    strong_long_threshold = 0.80 if is_hl_only else 0.75

    if eff_pct >= strong_long_threshold and divergence != "BEAR-DIV":
        # Regime instability cap — no STRONG_LONG in choppy symbols
        strong_long_label = "STRONG_LONG"
        instability_note = ""
        if regime_unstable:
            strong_long_label = "LIGHT_LONG"
            instability_note = f" [regime chop: {regime_changes_7d} changes/7d — capped LIGHT_LONG]"
            warnings.append(f"Regime flipped {regime_changes_7d} times in 7d — conviction capped")

        # MARKUP: stricter — needs 85% + early-trend z-score
        if regime == "MARKUP" and eff_pct >= 0.85 and 0 < z < 1.0 and not markup_fade_blocked:
            _tag = f"[{conditions_met}/{conditions_total} cond, {effective:.1f}/{total_max:.0f} eff ({eff_pct:.0%}) MARKUP-strict]"
            out.signal = strong_long_label if MARKUP_STRONG_OK else "LIGHT_LONG"
            out.reason = " + ".join(_reason_parts()) + f" {_tag}{instability_note}"
            out.warnings = warnings
            return _cvd_return()
        # MARKUP with 75-85% or extended z: downgrade to LIGHT_LONG
        # (the 40.7% WR zone we're trying to avoid)
        if regime == "MARKUP" and z > -0.5 and z < markup_z_max and not markup_fade_blocked:
            out.signal = "LIGHT_LONG"
            out.reason = " + ".join(_reason_parts()) + f" [MARKUP downgrade: eff={eff_pct:.0%} or z={z:.2f} outside strict band]{instability_note}"
            out.warnings = warnings
            return _cvd_return()
        # ACCUM/CAP with full confirmation. The 68.4% win rate quoted above (n=38) was not reproduced by the
        # replay: 18-36% over windows 1-9, P&L flat to slightly negative. Removing the path did not clear the
        # declared bar either (variant J, docs/reviews/rule-lab-study.md), so it stays.
        if regime in ("ACCUM", "CAP") and ACCUM_STRONG_OK:
            _tag = f"[{conditions_met}/{conditions_total} cond, {effective:.1f}/{total_max:.0f} eff ({eff_pct:.0%})]"
            out.signal = strong_long_label
            out.reason = " + ".join(_reason_parts()) + f" {_tag}{instability_note}"
            out.warnings = warnings
            return _cvd_return()
    # STRONG_LONG with 55%+ effective but blocked by funding
    elif eff_pct >= 0.55 and funding_regime == "CROWDED_LONG":
        # Downgrade STRONG_LONG → LIGHT_LONG due to crowded funding
        if (regime in ("MARKUP", "ACCUM") and divergence != "BEAR-DIV"
                and not (regime == "MARKUP" and (markup_fade_blocked or z >= crowded_z_max))):
            out.signal = "LIGHT_LONG"
            out.reason = " + ".join(_reason_parts()) + " [downgraded: crowded funding]"
            out.warnings = warnings
            return _cvd_return()

    # --- ACCUMULATE: specific ACCUM regime conditions ---
    # Gated by Fear & Greed: only accumulate in Fear territory
    if (
        regime == "ACCUM"
        and z < 0
        and vol_low
        and confidence > CONF_ACCUM
        and mkt_consensus != "RISK-OFF"
        and heat < HEAT_ENTRY_ZONE
    ):
        if fg_known and fear_greed <= FNG_FEAR:
            out.signal = "ACCUMULATE"
            out.reason = " + ".join(_reason_parts()) + f" [ACCUM + F&G={fear_greed}]"
            out.warnings = warnings
            return _cvd_return()
        else:
            # Not fearful enough — signal as WAIT with note
            warnings.append(f"ACCUM conditions met but F&G={fear_greed} > {FNG_FEAR} — waiting for fear" if fg_known
                            else "ACCUM conditions met but Fear & Greed unavailable — waiting for a reading")
            # Fall through to LIGHT_LONG evaluation

    # --- ACCUMULATE via absorption (non-CAP regimes) ---
    # Absorption = declining volume on dips → institutional accumulation.
    # Only valid in ACCUM/REACC regimes with supportive consensus.
    # CAP absorption has its own path below; MARKUP/BLOWOFF are above BMSB
    # where absorption is contradictory.
    if (
        is_absorption
        and regime in ("ACCUM", "REACC")
        and mkt_consensus != "RISK-OFF"
        and confidence > CONF_ACCUM      # 0.40
        and heat < HEAT_ENTRY_ZONE
    ):
        out.signal = "ACCUMULATE"
        out.reason = " + ".join(_reason_parts()) + " [absorption in " + regime + "]"
        out.warnings = warnings
        return _cvd_return()

    # --- REVIVAL_SEED: CAP with strong bottom signals ---
    # Gated by Fear & Greed: revival seeds only in Fear territory
    if (
        regime == "CAP"
        and z < -1.0
        and vol_high
        and confidence > CONF_REVIVAL
        and mkt_consensus != "RISK-OFF"
        and fg_known and fear_greed <= FNG_FEAR
    ):
        signal = "REVIVAL_SEED"
        if floor_confirmed:
            signal = "REVIVAL_SEED_CONFIRMED"
            warnings.append("Floor confirmed — high confidence revival setup")
        # OI LIQUIDATING boosts confidence (capitulation = opportunity)
        if oi_trend == "LIQUIDATING":
            warnings.append("OI liquidation cascade — capitulation likely near")
        out.signal = signal
        out.reason = " + ".join(_reason_parts()) + f" [CAP revival + F&G={fear_greed}]"
        out.warnings = warnings
        return _cvd_return()

    # --- LIGHT_LONG: >= 40% effective weighted score + supportive regime ---
    if eff_pct >= LIGHT_LONG_MIN and regime in ("MARKUP", "REACC", "ACCUM") and not markup_fade_blocked:
        # MARKUP LIGHT_LONG: extended z (1.0-2.0) with decent confidence
        if (regime == "MARKUP" and 1.0 < z < markup_z_max
                and confidence > CONF_LIGHT
                and heat < HEAT_WARNING
                and mkt_consensus != "RISK-OFF"
                and divergence != "BEAR-DIV"):
            out.signal = "LIGHT_LONG"
            out.reason = " + ".join(_reason_parts()) + " [MARKUP extended]"
            out.warnings = warnings
            return _cvd_return()

        # MARKUP LIGHT_LONG: moderate z with conditions support
        if (regime == "MARKUP" and 0 < z < markup_z_max
                and confidence > CONF_LIGHT
                and heat < heat_block
                and mkt_consensus in (("RISK-ON", "MIXED") if MODERATE_MIXED_OK else ("RISK-ON",))
                and divergence != "BEAR-DIV"):
            out.signal = "LIGHT_LONG"
            out.reason = " + ".join(_reason_parts()) + f" [{effective:.1f}/{total_max:.0f} effective]"
            out.warnings = warnings
            return _cvd_return()

        # REACC LIGHT_LONG: live scorecard shows 34.1% WR (n=44) here —
        # the worst long setup in the system. Require CVD BULLISH + SPOT_LED
        # (genuine demand) before firing. Otherwise downgrade to ACCUMULATE
        # which has 62.5% WR in REACC (n=64).
        if (regime == "REACC" and z < 0.5
                and confidence > CONF_LIGHT
                and heat < HEAT_WARNING
                and mkt_consensus in ("RISK-ON", "MIXED")):
            cvd_demand = (cvd_trend == "BULLISH" and spot_dominance == "SPOT_LED")
            if cvd_demand:
                out.signal = "LIGHT_LONG"
                out.reason = " + ".join(_reason_parts()) + " [REACC + CVD demand]"
                out.warnings = warnings
                return _cvd_return()
            # No CVD demand confirmation → demote to ACCUMULATE (62.5% WR)
            out.signal = "ACCUMULATE"
            out.reason = " + ".join(_reason_parts()) + " [REACC no CVD demand → ACCUMULATE]"
            out.warnings = warnings + ["REACC LIGHT_LONG demoted: no CVD/spot confirmation (34% WR zone)"]
            return _cvd_return()

    # --- CAP without strong revival conditions ---
    if regime == "CAP" and z < -1.0 and confidence > CONF_REVIVAL:
        if is_absorption:
            out.signal = "ACCUMULATE"
            out.reason = " + ".join(_reason_parts()) + " [CAP absorption]"
            out.warnings = warnings
            return _cvd_return()

    # -----------------------------------------------------------------------
    # STEP 3: DEFAULT — WAIT
    # -----------------------------------------------------------------------

    out.signal = "WAIT"
    out.reason = " + ".join(_reason_parts()) + f" [{effective:.1f}/{total_max:.0f} effective ({eff_pct:.0%}) — insufficient]"
    out.warnings = warnings
    return _apply_cvd_modifiers(
        out, cvd_trend, cvd_divergence, spot_dominance,
        long_short_ratio, liquidation_24h_usd, top_trader_lsr,
    )


def enforce_signal_constraints(signal: str, *, entry_blocked=False, strong_long_blockers=()) -> str:
    """Final eligibility check; modifiers may not erase mandatory restrictions."""
    if signal in _BULL_SIGNALS and entry_blocked:
        return "WAIT"
    if signal == "STRONG_LONG" and (strong_long_blockers or STRONG_LONG_CAP):
        return "LIGHT_LONG"
    return signal


@wraps(_synthesize_signal)
def synthesize_signal(*args, **kwargs) -> SynthesizedSignal:
    out = _synthesize_signal(*args, **kwargs)
    final = enforce_signal_constraints(out.signal, entry_blocked=out.entry_blocked,
                                       strong_long_blockers=out.strong_long_blockers)
    if final != out.signal:
        reason = ("entries blocked" if out.entry_blocked else ", ".join(out.strong_long_blockers)
                  or "Strong long capped at Light long")
        out.reason += f" [final eligibility: {reason}]"
        out.warnings.append(reason)
        out.signal = final
    return out
