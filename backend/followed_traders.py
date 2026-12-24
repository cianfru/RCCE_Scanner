"""
Followed traders: a shortlist of wallets whose position changes are recorded, and whose
larger opens, closes and flips go to Telegram (through tg_alerts). Not tied to a connected
wallet (the app logs in with the access code); adding or removing needs the admin key like
every other change, or /follow in the Telegram chat.

A change is found by comparing two readings of the wallet: a new coin/side is an open, a
missing one a close, and a coin quantity up or down by at least a quarter an add or a
cut. Changes under MIN_USD are ignored. Followed wallets are read every 5 minutes, also while
nobody is viewing (hl_intelligence, hl_cadence.FOLLOWED_S).
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections import deque
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from wallet_names import codename

logger = logging.getLogger(__name__)

MIN_USD = 10_000
SIZE_STEP = 0.25
MAX_EVENTS = 300

_dir = Path(os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", ""))
if not str(_dir) or not _dir.is_dir():
    _dir = Path(__file__).resolve().parent / "data"
PATH = _dir / "followed_traders.json"

_items: Dict[str, dict] = {}
_events: deque = deque(maxlen=MAX_EVENTS)
_loaded = False


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        raw = json.loads(PATH.read_text())
        _items.update(raw.get("traders", {}))
        _events.extend(raw.get("events", [])[-MAX_EVENTS:])
    except (OSError, ValueError):
        pass


def _save() -> None:
    try:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"traders": _items, "events": list(_events)}))
        os.replace(tmp, PATH)
    except OSError as exc:
        logger.warning("followed traders: save failed: %s", exc)


def addresses() -> set:
    """Every followed wallet: the owner's list, plus (with accounts on) every wallet some
    account follows, so each is read once however many people follow it."""
    _load()
    out = set(_items)
    try:
        import accounts
        out |= accounts.followed_union()
    except Exception as exc:
        logger.debug("followed traders: account follows not read: %s", exc)
    return out


def items() -> Dict[str, dict]:
    _load()
    return dict(_items)


def add(address: str, note: str = "") -> bool:
    _load()
    a = address.lower()
    if a in _items:
        return False
    _items[a] = {"added": time.time(), "note": note[:80]}
    _save()
    return True


def remove(address: str) -> bool:
    _load()
    if _items.pop(address.lower(), None) is None:
        return False
    _save()
    return True


def events(address: Optional[str] = None, limit: int = 50) -> List[dict]:
    _load()
    out = [e for e in reversed(_events) if address is None or e["address"] == address.lower()]
    return out[:limit]


def diff(prev: Dict[tuple, dict], cur: Dict[tuple, dict]) -> List[dict]:
    """Position changes between two readings. Keys are (coin, side); values carry size
    (coin quantity), size_usd, entry_px and mark_px."""
    out = []
    for k, p in cur.items():
        q = prev.get(k)
        if q is None:
            if p["size_usd"] >= MIN_USD:
                out.append({"kind": "open", "coin": k[0], "side": k[1], "usd": p["size_usd"], "px": p["entry_px"]})
            continue
        a, b = abs(q.get("size") or 0), abs(p.get("size") or 0)
        if not a:
            continue
        delta_usd = abs(b - a) * (p.get("mark_px") or 0)
        if delta_usd < MIN_USD:
            continue
        if b >= a * (1 + SIZE_STEP):
            out.append({"kind": "add", "coin": k[0], "side": k[1], "usd": p["size_usd"], "delta_usd": delta_usd,
                        "px": p.get("mark_px")})
        elif b <= a * (1 - SIZE_STEP):
            out.append({"kind": "cut", "coin": k[0], "side": k[1], "usd": p["size_usd"], "delta_usd": delta_usd,
                        "px": p.get("mark_px")})
    for k, q in prev.items():
        if k not in cur and q["size_usd"] >= MIN_USD:
            out.append({"kind": "close", "coin": k[0], "side": k[1], "usd": q["size_usd"], "px": q.get("mark_px")})
    return out


def _usd(v: float) -> str:
    return f"${v / 1e6:.1f}M" if v >= 1e6 else f"${v / 1e3:.0f}K" if v >= 1e3 else f"${v:.0f}"


def _px(v) -> str:
    return "?" if not v else f"{v:.4g}" if v < 1000 else f"{v:,.0f}"


_VERB = {"open": "opened", "close": "closed", "flip": "flipped to", "add": "added to", "cut": "cut"}


def _holds(holdings: Iterable[dict]) -> str:
    hold = sorted(holdings, key=lambda p: -p["size_usd"])
    if not hold:
        return "holds nothing now"
    top = ", ".join(f"{p['side']} {p['coin']} {_usd(p['size_usd'])}" for p in hold[:3])
    return "holds " + top + (f" +{len(hold) - 3}" if len(hold) > 3 else "")


def alerts(changes: List[dict], min_usd: float) -> List[dict]:
    """The changes worth an instant message: opens and closes of at least min_usd, and flips
    (a close and an open of the other side of one coin in the same reading). Adds and cuts
    stay in the app's record."""
    by_coin: Dict[str, dict] = {}
    for c in changes:
        by_coin.setdefault(c["coin"], {})[c["kind"]] = c
    out = []
    for coin, k in by_coin.items():
        if "open" in k and "close" in k and k["open"]["side"] != k["close"]["side"]:
            if max(k["open"]["usd"], k["close"]["usd"]) >= min_usd:
                out.append(dict(k["open"], kind="flip"))
            continue
        for kind in ("open", "close"):
            if kind in k and k[kind]["usd"] >= min_usd:
                out.append(k[kind])
    return out


def message(address: str, cohort: str, change: dict, holdings: Iterable[dict], note: Optional[str] = None) -> str:
    """One change, in the house style (HTML): who and what, then the cohort and what they hold.
    ``note`` defaults to the owner's note on the wallet."""
    from tg_alerts import coin_b, esc
    if note is None:
        note = _items.get(address, {}).get("note")
    who = esc(codename(address) + (f" · {note}" if note else ""))
    head = (f"{who} {_VERB[change['kind']]} {esc(change['side'])} {coin_b(change['coin'])} "
            f"{_usd(change['usd'])} at {_px(change['px'])}")
    return head + "\n" + esc(f"{cohort[:1].upper()}{cohort[1:]} · {_holds(holdings)}")


def record(address: str, cohort: str, ts: float, changes: List[dict], holdings: List[dict]) -> None:
    """Store the changes and send the ones worth a message through the alert gate (category
    "followed": opens, closes and flips of at least the /alerts size, once per coin a day).
    Best effort, never raises."""
    if not changes:
        return
    if address in _items or not _account_only(address):
        for c in changes:
            _events.append({"address": address, "cohort": cohort, "ts": ts, **c})
        _save()
        try:
            import tg_alerts as ta
            for c in alerts(changes, float(ta.settings().get("follow_min_usd") or MIN_USD)):
                text = message(address, cohort_label(cohort), c, holdings)
                ta.submit_nowait("followed", f"{address}:{c['coin']}:{c['kind']}", text, text.split("\n")[0])
        except Exception as exc:
            logger.debug("followed traders: telegram not sent: %s", exc)
    try:
        import user_alerts
        user_alerts.followed_changes(address, cohort, ts, changes, holdings)
    except Exception as exc:
        logger.debug("followed traders: account alerts not sent: %s", exc)


def _account_only(address: str) -> bool:
    """Followed by accounts but not on the owner's list (those changes are the accounts')."""
    try:
        import accounts
        return address in accounts.followed_union()
    except Exception:
        return False


def cohort_label(cohort: str) -> str:
    return {"profitable": "profitable trader", "large": "large account"}.get(cohort, cohort)


def chat_ids() -> set:
    """Where alerts go: TELEGRAM_ALLOWED_CHATS, plus every chat registered with /watch."""
    from tg_alerts import default_chats
    return set(default_chats())


def telegram_status(cat: str) -> str:
    """"ready", "muted" (the category is off in /alerts), "no-chat" (bot running but nobody to
    send to) or "off" (no bot)."""
    try:
        from telegram_bot import get_telegram_bot
        bot = get_telegram_bot()
        if not getattr(bot, "app", None) or not getattr(bot, "_running", False):
            return "off"
    except Exception:
        return "off"
    if not chat_ids():
        return "no-chat"
    from tg_alerts import enabled
    return "ready" if enabled(cat) else "muted"
