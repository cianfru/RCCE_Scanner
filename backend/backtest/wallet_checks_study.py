"""
The signals with and without the tracked-wallet checks (docs/reviews/wallet-checks-study.md, declared before any result).

The live decision reads, per coin, which way HyperLens's tracked wallets lean: two half-weight entry checks, and an
upgrade of Accumulate to Light long when they lean clearly long. The list behind it is picked again every day, and no
record of it reaches back over the replay's years, so the replay has always run without the checks. Here the recorded
decision inputs of backtest/rule_capture.py are run again with a reading put in (an "arm"):

  none      the checks out (the replay as it stands)
  neutral, bull20, bull50, bear50   the same reading on every coin and bar: the limits of what the checks can do
  noise0-4  a reading drawn per coin and week, a third each long, neutral and short: a list that knows nothing
  rebuilt   BTC, ETH and SOL, September 2025 to September 2026: Hyperliquid's smart-money wallets as rebuilt from their
            trades (seeds/wallet_history_seed.json), each bar reading the last finished day

    python -m backtest.wallet_checks_study --cap <prefix> --tf 4h|1d --out <result.json>        (from backend/)
    python -m backtest.wallet_checks_study --cap <primary prefix> --tf 4h|1d --out <result.json> --rebuilt
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple

DAY_S = 86_400
LEAN = 0.15                                          # hl_intelligence: past this the lean is called long or short
Reading = Tuple[str, float, float]                   # trend, confidence, wallet-count balance
NEUTRAL: Reading = ("NEUTRAL", 0.0, 0.0)
FIXED: Dict[str, Reading] = {"neutral": NEUTRAL, "bull20": ("BULLISH", 0.20, 0.30),
                             "bull50": ("BULLISH", 0.50, 0.50), "bear50": ("BEARISH", 0.50, -0.50)}
NOISE = [f"noise{k}" for k in range(5)]
REBUILT_COINS = ("BTC", "ETH", "SOL")
SEED = Path(__file__).resolve().parent.parent / "seeds" / "wallet_history_seed.json"


def noise_reading(k: int, coin: str, close_s: float) -> Reading:
    """One of long, neutral and short for the coin's whole week, the same on every run."""
    week = int(close_s // (7 * DAY_S))
    d = hashlib.sha256(f"{k}:{coin}:{week}".encode()).digest()
    return (FIXED["bull50"], NEUTRAL, FIXED["bear50"])[int.from_bytes(d[:4], "big") % 3]


def reading_of(long: int, short: int, wallets: int) -> Reading:
    """The live formula (hl_intelligence) with counts alone: dollars per coin were not rebuilt."""
    n = long + short
    if not n or not wallets:
        return NEUTRAL
    ratio = (long - short) / n
    trend = "BULLISH" if ratio > LEAN else "BEARISH" if ratio < -LEAN else "NEUTRAL"
    return trend, min(1.0, abs(ratio) * math.sqrt(min(1.0, n / wallets))), ratio


def rebuilt_readings(seed: Optional[dict] = None) -> Dict[Tuple[str, int], Reading]:
    seed = seed or json.loads(SEED.read_text())
    col = seed["columns"].index("wallets")
    wallets = {r[0]: r[col] for r in seed["groups"]["smart"]}
    return {(coin, d): reading_of(lo, sh, wallets[d]) for coin in REBUILT_COINS
            for d, lo, sh in seed["coins"][coin]["smart"] if d in wallets}


def last_day(close_s: float) -> int:
    """The last day finished at a bar's close."""
    return int(round(close_s)) // DAY_S - 1


def reader(arm: str, rebuilt: Optional[dict] = None):
    """(coin, close in seconds) -> a reading, or None for no wallet data."""
    if arm == "none":
        return lambda coin, t: None
    if arm in FIXED:
        return lambda coin, t: FIXED[arm]
    if arm in NOISE:
        k = int(arm[5:])
        return lambda coin, t: noise_reading(k, coin, t)
    if arm == "rebuilt":
        table = rebuilt if rebuilt is not None else rebuilt_readings()
        return lambda coin, t: table.get((coin, last_day(t)))
    raise ValueError(arm)


def synthesizer(arm: str, rebuilt: Optional[dict] = None):
    """signal_synthesizer.synthesize_signal with the arm's reading in place of the live one."""
    import signal_synthesizer as S
    real = S.synthesize_signal                       # held now: the lab puts this arm in its place while it runs
    read = reader(arm, rebuilt)

    def call(row, **ctx):
        got = read(row["symbol"].split("/")[0], row["signal_bar_close_time"])
        trend, conf, ratio = got or NEUTRAL
        ctx.update(has_hyperlens=got is not None, hl_consensus_trend=trend, hl_consensus_confidence=conf,
                   hl_consensus_net_ratio=ratio)
        before, S.WALLET_CHECKS = S.WALLET_CHECKS, True      # the arms measure the checks, on or off in the app
        try:
            return real(row, **ctx)
        finally:
            S.WALLET_CHECKS = before
    return call


def compound(wins: List[dict]) -> float:
    t = 1.0
    for w in wins:
        t *= 1 + w["total_return_pct"] / 100
    return 100 * (t - 1)


def changes(a: List[dict], b: List[dict], first_ms: float, coins=None) -> dict:
    """How many coin-bars carry another signal than without the checks, and which way most often."""
    n, moved = 0, collections.Counter()
    for x, y in zip(a, b):
        assert (x["timestamp"], x["symbol"]) == (y["timestamp"], y["symbol"])
        if x["timestamp"] < first_ms or (coins and x["symbol"].split("/")[0] not in coins):
            continue
        n += 1
        if x["signal"] != y["signal"]:
            moved[f"{x['signal']} > {y['signal']}"] += 1
    return {"bars": n, "changed": sum(moved.values()), "moves": dict(moved.most_common(6))}


def _job(args):
    paths, arms, wins, end, coins, rows_file = args
    import pickle
    from backtest import rule_lab as L
    table = rebuilt_readings() if "rebuilt" in arms else None
    rows = L.run(paths, {a: {"synthesize_signal": synthesizer(a, table)} for a in ["none"] + arms}, extra=False,
                 fields=L.SLIM)
    if rows_file:                                    # the arm "none" must be the replay itself, row for row
        want = pickle.loads(Path(rows_file).read_bytes())
        bad = L.same(rows["none"], want, ("timestamp", "symbol", "confluence_label") + L.SLIM)
        if bad:
            raise SystemExit(f"the run without the checks is not the recorded replay: {bad[:3]}")
    keep = (lambda rs: [r for r in rs if r["symbol"].split("/")[0] in coins]) if coins else (lambda rs: rs)
    bmsb = L.bmsb_filter(end)
    first = wins[0]["start_ms"]
    return {a: {"windows": L.score(keep(rs), bmsb, wins), "changes": changes(rows["none"], rs, first, coins)}
            for a, rs in rows.items()}


def main(argv=None):
    from concurrent.futures import ProcessPoolExecutor
    from backtest.larsson_study import FREEZE_END, HOLDOUT, windows
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cap", required=True)
    ap.add_argument("--tf", choices=("4h", "1d"), required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--rebuilt", action="store_true", help="the rebuilt readings on BTC, ETH and SOL, windows 9 and 10")
    a = ap.parse_args(argv)
    if a.rebuilt:
        wins = [w for w in windows() if w["index"] >= HOLDOUT - 1]
        jobs = [([f"{a.cap}.cap", f"{a.cap}.holdout.cap"], ["rebuilt", *FIXED], wins, FREEZE_END, REBUILT_COINS, None)]
    else:
        wins = [w for w in windows() if w["index"] < HOLDOUT]
        arms = list(FIXED) + NOISE
        n = max(1, a.jobs)
        jobs = [([f"{a.cap}.cap"], arms[i::n], wins, windows()[HOLDOUT - 2]["end"], None, f"{a.cap}.rows.pkl")
                for i in range(n)]
    res = {}
    with ProcessPoolExecutor(len(jobs)) as ex:
        for part in ex.map(_job, jobs):
            res.update(part)
    Path(a.out).write_text(json.dumps({"tf": a.tf, "cap": a.cap, "results": res}, indent=1, default=float))
    for k, r in res.items():
        c = r["changes"]
        print(f"{k:<8} {compound(r['windows']):+7.1f}%  worst {min(w['total_return_pct'] for w in r['windows']):+6.1f}%"
              f"  trades {sum(w.get('trades', w.get('n_trades', 0)) or 0 for w in r['windows']):>5}"
              f"  changed {100 * c['changed'] / max(1, c['bars']):.1f}%  {c['moves']}")


if __name__ == "__main__":
    main()
