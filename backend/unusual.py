"""
Unusual moves on Hyperliquid's perps: price shocks, wide swings, extreme funding and open-interest
jumps, from one ``metaAndAssetCtxs`` read a minute (weight 20 of the ~1,200 a minute per IP). It
runs whether or not anyone has the app open, so Telegram can reach the owner while they are away,
and the bell lists the last 24 hours.

What counts (Railway variables, defaults in brackets):

    shock    the mark price moved UNUSUAL_SHOCK_1H (20%) or more over the last 60 minutes, or
             UNUSUAL_SHOCK_15M (15%) over the last 15; critical from UNUSUAL_SHOCK_1H_CRIT (40%)
    swing    the last 60 minutes spanned UNUSUAL_SWING_1H (30%) from low to high while the net move
             is under half of that (a spike that came back); critical from UNUSUAL_SWING_1H_CRIT (50%)
    funding  the hourly rate at UNUSUAL_FUNDING_H (0.1%, about 876% a year) or beyond, either way;
             critical from UNUSUAL_FUNDING_H_CRIT (0.2%)
    oi       open interest, counted in coins so price moves do not inflate it, up UNUSUAL_OI_UP_1H
             (50%) or down UNUSUAL_OI_DOWN_1H (40%) over the last 60 minutes, on at least
             UNUSUAL_OI_MIN_USD ($500K); critical from +100% / -60%

Over the 30 days to 22 December 2026 (1-hour candles, 177 perps), a 20% hour happened 31 times and a
30% low-to-high hour 59 times, many of them on two coins; with the cooldown that is a few alerts a
day. Each coin and kind alerts once per UNUSUAL_COOLDOWN_MIN (180 minutes), funding once per
UNUSUAL_FUNDING_COOLDOWN_MIN (a day), and again at once when it turns critical. Replayed over the 24 hours to
22 December 2026 (1-minute closes, every perp), that is 11 events: 10 price moves and 1 funding extreme.

The numbers describe what happened, not what follows: in the declared study of extreme negative
funding (docs/reviews/negative-funding-study.md) the price fell more often than it spiked.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import deque
from pathlib import Path
from typing import Deque, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

INFO_URL = "https://api.hyperliquid.xyz/info"
INTERVAL_S = 60
HISTORY_S = 70 * 60          # a little over the longest window
KEEP_S = 24 * 3600           # events listed in the bell
MAX_EVENTS = 500


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def config() -> dict:
    return {
        "shock_1h": _f("UNUSUAL_SHOCK_1H", 0.20), "shock_1h_crit": _f("UNUSUAL_SHOCK_1H_CRIT", 0.40),
        "shock_15m": _f("UNUSUAL_SHOCK_15M", 0.15),
        "swing_1h": _f("UNUSUAL_SWING_1H", 0.30), "swing_1h_crit": _f("UNUSUAL_SWING_1H_CRIT", 0.50),
        "funding_h": _f("UNUSUAL_FUNDING_H", 0.001), "funding_h_crit": _f("UNUSUAL_FUNDING_H_CRIT", 0.002),
        "oi_up": _f("UNUSUAL_OI_UP_1H", 0.50), "oi_up_crit": _f("UNUSUAL_OI_UP_1H_CRIT", 1.00),
        "oi_down": _f("UNUSUAL_OI_DOWN_1H", 0.40), "oi_down_crit": _f("UNUSUAL_OI_DOWN_1H_CRIT", 0.60),
        "oi_min_usd": _f("UNUSUAL_OI_MIN_USD", 500_000),
        "cooldown_s": _f("UNUSUAL_COOLDOWN_MIN", 180) * 60,
        # Funding stays extreme for days once it gets there: once a day, unless it turns critical.
        "funding_cooldown_s": _f("UNUSUAL_FUNDING_COOLDOWN_MIN", 1440) * 60,
    }


def cooldown(cfg: dict, kind: str) -> float:
    return cfg["funding_cooldown_s"] if kind == "funding" else cfg["cooldown_s"]


# ------------------------------------------------------------------ state
Sample = Tuple[float, float, float, float]          # (time, mark price, hourly funding, open interest in coins)
_hist: Dict[str, Deque[Sample]] = {}
_last: Dict[Tuple[str, str], Tuple[float, str]] = {}  # (coin, kind) -> (alerted at, severity)
_events: Deque[dict] = deque(maxlen=MAX_EVENTS)

_dir = Path(os.environ["RAILWAY_VOLUME_MOUNT_PATH"]) if os.environ.get("RAILWAY_VOLUME_MOUNT_PATH") \
    else Path(__file__).resolve().parent / "data"
PATH = _dir / "unusual.json"


def reset() -> None:
    _hist.clear()
    _last.clear()
    _events.clear()
    _pending.clear()


# ------------------------------------------------------------------ reading
def parse(meta_ctxs) -> Dict[str, Tuple[float, float, float]]:
    """{coin: (mark price, hourly funding, open interest in coins)} from a metaAndAssetCtxs reply."""
    out: Dict[str, Tuple[float, float, float]] = {}
    try:
        meta, ctxs = meta_ctxs
        universe = meta["universe"]
    except (TypeError, ValueError, KeyError):
        return out
    for u, c in zip(universe, ctxs):
        if u.get("isDelisted"):
            continue
        try:
            px = float(c.get("markPx") or 0)
            fr = float(c.get("funding") or 0)
            oi = float(c.get("openInterest") or 0)
        except (TypeError, ValueError):
            continue
        if px > 0:
            out[u["name"]] = (px, fr, oi)
    return out


def record(rows: Dict[str, Tuple[float, float, float]], now: float) -> None:
    for coin, (px, fr, oi) in rows.items():
        h = _hist.setdefault(coin, deque())
        h.append((now, px, fr, oi))
        while h and now - h[0][0] > HISTORY_S:
            h.popleft()


def _at(h: Deque[Sample], now: float, ago: float, slack: float) -> Optional[Sample]:
    """The oldest sample from at most ``ago`` seconds back that is at least ``ago - slack`` old."""
    for s in h:
        age = now - s[0]
        if age <= ago + 60 and age >= ago - slack:
            return s
    return None


def measure(h: Deque[Sample], now: float) -> Optional[dict]:
    """The coin's moves over the windows, or None without a current sample."""
    if not h:
        return None
    t, px, fr, oi = h[-1]
    if now - t > 3 * INTERVAL_S:
        return None
    m = {"px": px, "funding": fr, "oi": oi, "oi_usd": oi * px}
    b1 = _at(h, now, 3600, 600)              # needs a sample 50 to 61 minutes old
    if b1:
        win = [s for s in h if s[0] >= b1[0]]
        lo, hi = min(s[1] for s in win), max(s[1] for s in win)
        m.update(ch_1h=px / b1[1] - 1, range_1h=hi / lo - 1, oi_ch_1h=(oi / b1[3] - 1) if b1[3] > 0 else None,
                 oi_usd_before=b1[3] * b1[1])
    b15 = _at(h, now, 900, 180)              # a sample 12 to 16 minutes old
    if b15:
        m["ch_15m"] = px / b15[1] - 1
    return m


def classify(m: dict, cfg: dict) -> List[dict]:
    """The coin's unusual readings now: [{kind, severity, direction, value, headline}]."""
    out = []
    ch1, ch15, rng = m.get("ch_1h"), m.get("ch_15m"), m.get("range_1h")
    if ch1 is not None and abs(ch1) >= cfg["shock_1h"]:
        out.append({"kind": "shock", "severity": "critical" if abs(ch1) >= cfg["shock_1h_crit"] else "high",
                    "direction": "up" if ch1 > 0 else "down", "value": ch1,
                    "headline": f"{ch1 * 100:+.0f}% in the last hour"})
    elif ch15 is not None and abs(ch15) >= cfg["shock_15m"]:
        out.append({"kind": "shock", "severity": "high", "direction": "up" if ch15 > 0 else "down", "value": ch15,
                    "headline": f"{ch15 * 100:+.0f}% in 15 minutes"})
    if rng is not None and rng >= cfg["swing_1h"] and ch1 is not None and abs(ch1) < rng / 2:
        out.append({"kind": "swing", "severity": "critical" if rng >= cfg["swing_1h_crit"] else "high",
                    "direction": "both", "value": rng,
                    "headline": f"Swung {rng * 100:.0f}% within the hour, now {ch1 * 100:+.0f}%"})
    fr = m.get("funding") or 0
    if abs(fr) >= cfg["funding_h"]:
        out.append({"kind": "funding", "severity": "critical" if abs(fr) >= cfg["funding_h_crit"] else "high",
                    "direction": "up" if fr > 0 else "down", "value": fr,
                    "headline": f"Funding {fr * 8760 * 100:+,.0f}% a year ({fr * 100:+.3f}% an hour)"})
    oc = m.get("oi_ch_1h")
    if oc is not None and max(m.get("oi_usd") or 0, m.get("oi_usd_before") or 0) >= cfg["oi_min_usd"]:
        if oc >= cfg["oi_up"]:
            out.append({"kind": "oi", "severity": "critical" if oc >= cfg["oi_up_crit"] else "high",
                        "direction": "up", "value": oc, "headline": f"Open interest {oc * 100:+.0f}% in the last hour"})
        elif oc <= -cfg["oi_down"]:
            out.append({"kind": "oi", "severity": "critical" if oc <= -cfg["oi_down_crit"] else "high",
                        "direction": "down", "value": oc, "headline": f"Open interest {oc * 100:+.0f}% in the last hour"})
    return out


def due(coin: str, kind: str, severity: str, now: float, cooldown_s: float) -> bool:
    """Alert once per coin and kind per cooldown, and again at once when it turns critical."""
    prev = _last.get((coin, kind))
    if prev is None or now - prev[0] >= cooldown_s or (severity == "critical" and prev[1] != "critical"):
        _last[(coin, kind)] = (now, severity)
        return True
    return False


def _price(px: float) -> str:
    if px >= 1000:
        return f"${px:,.0f}"
    if px >= 1:
        return f"${px:,.2f}"
    return f"${px:.4g}"


def snapshot(m: dict) -> str:
    """One line with the coin's price, hour, funding and open interest."""
    parts = [_price(m["px"])]
    if m.get("ch_1h") is not None:
        parts.append(f"1h {m['ch_1h'] * 100:+.0f}%")
    parts.append(f"funding {m['funding'] * 8760 * 100:+,.0f}%/yr")
    oi = f"OI ${m['oi_usd'] / 1e6:,.1f}M"
    if m.get("oi_ch_1h") is not None:
        oi += f" ({m['oi_ch_1h'] * 100:+.0f}% 1h)"
    parts.append(oi)
    return " · ".join(parts)


_TYPE = {"shock": "PRICE_SHOCK", "swing": "PRICE_SWING", "funding": "EXTREME_FUNDING", "oi": "OI_SURGE"}


def tick(rows: Dict[str, Tuple[float, float, float]], now: float, symbols: Optional[Dict[str, str]] = None,
         cfg: Optional[dict] = None) -> List[dict]:
    """Record one reading and return the new events (also kept for the bell)."""
    cfg = cfg or config()
    record(rows, now)
    new = []
    for coin in rows:
        m = measure(_hist[coin], now)
        if not m:
            continue
        for c in classify(m, cfg):
            if not due(coin, c["kind"], c["severity"], now, cooldown(cfg, c["kind"])):
                continue
            ev = {"symbol": (symbols or {}).get(coin.upper(), f"{coin.upper()}/USDT"), "coin": coin,
                  "anomaly_type": _TYPE[c["kind"]], "kind": c["kind"], "severity": c["severity"],
                  "direction": c["direction"], "current_value": round(c["value"], 6),
                  "context": c["headline"], "detail": snapshot(m), "timestamp": now,
                  "dedup_key": f"unusual:{coin}:{c['kind']}:{int(now)}", "source": "unusual"}
            _events.appendleft(ev)
            new.append(ev)
    while _events and now - _events[-1]["timestamp"] > KEEP_S:
        _events.pop()
    return new


def recent(hours: float = 24, now: Optional[float] = None) -> List[dict]:
    now = now or time.time()
    return [e for e in _events if now - e["timestamp"] <= hours * 3600]


# ------------------------------------------------------------------ storage
def load() -> None:
    try:
        raw = json.loads(PATH.read_text())
    except (OSError, ValueError):
        return
    now = time.time()
    for e in reversed(raw.get("events") or []):
        if isinstance(e, dict) and now - float(e.get("timestamp") or 0) <= KEEP_S:
            _events.appendleft(e)
    for k, v in (raw.get("last") or {}).items():
        coin, _, kind = k.rpartition(":")
        if coin and now - float(v[0]) < 24 * 3600:
            _last[(coin, kind)] = (float(v[0]), str(v[1]))


def save() -> None:
    try:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"events": list(_events),
                                   "last": {f"{c}:{k}": list(v) for (c, k), v in _last.items()}}))
        os.replace(tmp, PATH)
    except OSError as exc:
        logger.debug("unusual: save failed: %s", exc)


# ------------------------------------------------------------------ the loop
def _symbols() -> Dict[str, str]:
    """Hyperliquid coin (upper case) -> the scanner's symbol."""
    try:
        import hyperliquid_universe as hu
        return {str(m.get("coin", "")).upper(): s for s, m in hu.MARKETS.items() if m.get("kind") == "perpetual"}
    except Exception:
        return {}


RETRY_S = 30 * 60
_pending: List[dict] = []    # events whose Telegram send failed, retried each minute for RETRY_S


async def _notify(events: List[dict], now: Optional[float] = None) -> None:
    """Telegram, category "unusual": quiet hours apply, the daily cap does not. Each event keeps the
    outcome ("sent", "held" for quiet hours or a pause, "off", "dup", "nobody" when nothing went out);
    a send that failed is tried again each minute for half an hour."""
    try:
        import tg_alerts as ta
    except Exception:
        return
    now = now or time.time()
    for e in events:
        text = f"{ta.coin_b(e['coin'])} · {ta.esc(e['context'])}\n{ta.esc(e['detail'])}"
        try:
            verdict = await ta.submit("unusual", f"{e['coin']}:{e['kind']}:{e['severity']}", text,
                                      window=cooldown(config(), e["kind"]), capless=True)
        except Exception as exc:
            logger.warning("unusual: telegram failed: %s", exc)
            verdict = "nobody"
        e["telegram"] = verdict
        if verdict == "nobody" and now - e["timestamp"] < RETRY_S:
            if e not in _pending:
                _pending.append(e)
        elif e in _pending:
            _pending.remove(e)
    _pending[:] = [e for e in _pending if now - e["timestamp"] < RETRY_S]
    if events:
        logger.info("unusual: telegram %s", ", ".join(f"{e['coin']} {e['kind']} {e.get('telegram')}" for e in events))


async def run(interval: float = INTERVAL_S) -> None:
    import aiohttp
    import hl_calls
    load()
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            started = time.time()
            try:
                hl_calls.record("metaAndAssetCtxs")
                async with session.post(INFO_URL, json={"type": "metaAndAssetCtxs"}) as resp:
                    if resp.status == 429:
                        hl_calls.rate_limited()
                    resp.raise_for_status()
                    rows = parse(await resp.json())
                if rows:
                    new = tick(rows, time.time(), _symbols())
                    retry = [e for e in _pending if e not in new]
                    if new:
                        logger.info("unusual: %s", ", ".join(f"{e['coin']} {e['kind']} {e['severity']}" for e in new))
                    if new or retry:
                        await _notify(new + retry)
                        save()
            except Exception as exc:
                logger.debug("unusual: read failed: %s", exc)
            await asyncio.sleep(max(5.0, interval - (time.time() - started)))
