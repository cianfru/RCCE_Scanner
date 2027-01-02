"""
The market as a whole by stretch, for the Market page's Stages tab and the Chart tab's average coin.

- Each coin's score is the engine's daily z (rcce_engine._calc_zscore_hybrid): how far the price is from the line that best
  fits its last 300 days, against how far it usually is. The stage is read on the page from the median score.
- The average coin: every day's mean log return of the coins with a score, chained into one price: what
  the coins did on average. A move past x3 in a day is capped (bad data). It held back the day's largest and smallest 5%
  until 1 Jan 2027: coins' largest days are mostly up, so that line fell about a third a year more than the typical coin.
  Before the live window it comes from seeds/average_coin_seed.json
  (backtest/average_coin_history.py).

Built once a day by the market-history job from the daily candles it reads anyway (no request of its own), kept in a small
file on the data volume. Context, not a signal: docs/drafts/market-stretch, docs/reviews/above-typical-study.md.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Dict, Optional

import numpy as np

logger = logging.getLogger(__name__)

SEED_PATH = Path(__file__).resolve().parent / "seeds" / "average_coin_seed.json"
SCORE_DAYS, PRICE_DAYS = 400, 990        # a score needs 600 candles before it, a line 300: the job reads 1,000
MIN_BARS, MIN_COINS, LINE = 200, 40, 300
CAP = float(np.log(3))
ZERO, LIMIT, NONE = 80, 45, "!"          # a score as one character: chr(80 + tenths), within 4.5; "!" for none

_state: Optional[dict] = None
_view: Optional[dict] = None
_seed: Optional[dict] = None


def _path() -> Path:
    hl = os.environ.get("HYPERLENS_DB_PATH")
    return Path(os.path.dirname(hl) if hl else Path(__file__).resolve().parent) / "market_stretch.npz"


def reset() -> None:
    global _state, _view, _seed
    _state = _view = _seed = None


def daily_moves(logp: np.ndarray, has: np.ndarray) -> np.ndarray:
    """The average coin's log return into each day after the first: coins that have a score on the day."""
    out = np.zeros(logp.shape[1] - 1)
    for t in range(1, logp.shape[1]):
        r = (logp[:, t] - logp[:, t - 1])[has[:, t]]
        r = r[np.isfinite(r)]
        if len(r):
            out[t - 1] = np.clip(r, -CAP, CAP).mean()
    return out


def slopes(logp: np.ndarray) -> np.ndarray:
    """The slope of the line through the LINE days ending on each day (nan before there are LINE days)."""
    x = np.arange(LINE) - (LINE - 1) / 2
    out = np.full(len(logp), np.nan)
    if len(logp) >= LINE:
        w = np.lib.stride_tricks.sliding_window_view(logp, LINE)
        out[LINE - 1:] = (w @ x) / (x @ x)
    return out


def build(closes: Dict[str, Dict[int, float]], last: int) -> Optional[dict]:
    """From {pair: {day: close}} up to day `last`: closes, scores and the average coin's moves. None when too thin."""
    from engines.rcce_engine import _calc_zscore_hybrid, _linreg
    names, price, score, has, up, below = [], [], [], [], [], []
    for pair in sorted(closes):
        d = closes[pair]
        days = sorted(x for x in d if x <= last)
        gap = max((i for i in range(1, len(days)) if days[i] - days[i - 1] > 5), default=0)   # a ticker used again
        days = days[gap:]
        if len(days) < MIN_BARS or days[-1] != last:
            continue
        logp = np.log(np.array([d[x] for x in days]))
        z = _calc_zscore_hybrid(np.exp(logp), 200, LINE)
        z[:MIN_BARS - 1] = np.nan
        dist = logp - _linreg(logp, LINE)
        sl = slopes(logp)
        row = lambda v, n: _place(days, v, last, n)
        names.append(pair)
        price.append(row(logp, PRICE_DAYS))
        has.append(np.isfinite(row(z, PRICE_DAYS)))
        score.append(row(z, SCORE_DAYS))
        up.append(row(np.where(np.isnan(sl), np.nan, sl > 0), SCORE_DAYS))
        below.append(row(np.where(np.isnan(dist), np.nan, dist < 0), SCORE_DAYS))
    if len(names) < MIN_COINS:
        return None
    share = lambda m: np.nan_to_num(np.nanmean(np.array(m), axis=0), nan=-1)
    price = np.array(price)
    return {"last": np.array(last), "names": np.array(names), "price": price.astype(np.float32), "score": np.array(score).astype(np.float32),
            "moves": daily_moves(price, np.array(has)), "up": share(up), "below": share(below)}


def _place(days, v, last: int, n: int) -> np.ndarray:
    out = np.full(n, np.nan)
    i = np.array(days) - (last - n + 1)
    k = i >= 0
    out[i[k]] = np.asarray(v, float)[k]
    return out


def last_day() -> Optional[int]:
    """The last day built, or None when nothing is kept or it holds another number of days (the job then builds again)."""
    s = _load()
    return int(s["last"]) if s and s["price"].shape[1] == PRICE_DAYS else None


def _load() -> Optional[dict]:
    global _state
    if _state is None:
        try:
            with np.load(_path(), allow_pickle=False) as f:
                _state = {k: f[k] for k in f.files}
        except FileNotFoundError:
            return None
        except Exception as exc:
            logger.warning("Market stretch: file unreadable (%s)", exc)
            return None
    return _state


def update(closes: Dict[str, Dict[int, float]], last: int) -> bool:
    """Rebuild from the day's candles and keep it. False when too few coins answered (the next run tries again)."""
    global _state, _view
    s = build(closes, last)
    if s is None:
        return False
    tmp = _path().with_suffix(".tmp.npz")
    np.savez_compressed(tmp, **s)
    os.replace(tmp, _path())
    _state, _view = s, None
    logger.info("Market stretch: %d coins to day %d", len(s["names"]), last)
    return True


def seed() -> dict:
    global _seed
    if _seed is None:
        try:
            _seed = json.loads(SEED_PATH.read_text())
        except FileNotFoundError:
            _seed = {"first": None, "moves": []}
    return _seed


def average(s: dict) -> dict:
    """The average coin as daily log moves in ten-thousandths: the seed's, then the live ones after its last day."""
    sd, live = seed(), [int(round(1e4 * x)) for x in s["moves"]]
    start = int(s["last"]) - len(live) + 1                       # the day of the first live move
    if sd["first"] is None:
        return {"first": start, "moves": live}
    end = sd["first"] + len(sd["moves"])                         # the day after the seed's last move
    if end < start:                                              # the seed is too old to join: live days only
        return {"first": start, "moves": live}
    return {"first": sd["first"], "moves": sd["moves"] + live[end - start:]}


def encode(row: np.ndarray) -> str:
    return "".join(NONE if not np.isfinite(v) else chr(ZERO + int(max(-LIMIT, min(LIMIT, round(10 * float(v)))))) for v in row)


def view() -> Optional[dict]:
    global _view
    s = _load()
    if s is None:
        return None
    if _view is None:
        _view = {"last": int(s["last"]), "first": int(s["last"]) - SCORE_DAYS + 1, "zero": ZERO,
                 "coins": [str(n)[:-4] for n in s["names"]], "scores": [encode(r) for r in s["score"]],
                 "up": [int(round(100 * x)) for x in s["up"]], "below": [int(round(100 * x)) for x in s["below"]],
                 "average": average(s)}
    return _view


def coin(name: str) -> Optional[dict]:
    """One coin's closes over the last PRICE_DAYS days, from its first one in the window."""
    s = _load()
    if s is None:
        return None
    k = np.flatnonzero(s["names"] == f"{name.upper()}USDT")
    if not len(k):
        return None
    p = s["price"][k[0]]
    a = int(np.argmax(np.isfinite(p)))
    return {"coin": name.upper(), "first": int(s["last"]) - len(p) + 1 + a,
            "closes": [None if not np.isfinite(v) else float(f"{np.exp(float(v)):.5g}") for v in p[a:]]}
