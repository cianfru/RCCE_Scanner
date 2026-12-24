"""Unusual moves (unusual.py): the windows, the thresholds, the cooldown and the 24-hour list, on made-up readings."""
import pytest

import tg_alerts as ta
import unusual as u

T0 = 1_800_000_000.0
CFG = u.config()


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    u.reset()
    monkeypatch.setattr(u, "PATH", tmp_path / "unusual.json")
    yield
    u.reset()


def feed(prices, funding=0.0, oi=None, coin="INIT", start=T0):
    """One reading a minute; returns every event raised along the way."""
    out = []
    for i, px in enumerate(prices):
        o = oi[i] if oi else 10_000_000.0
        out += u.tick({coin: (px, funding, o)}, start + 60 * i, {"INIT": "INIT/USDT"}, CFG)
    return out


def test_parse_skips_delisted_and_empty_prices():
    meta = {"universe": [{"name": "BTC"}, {"name": "OLD", "isDelisted": True}, {"name": "ZERO"}]}
    ctxs = [{"markPx": "100000", "funding": "0.0000125", "openInterest": "30000"},
            {"markPx": "1", "funding": "0", "openInterest": "1"}, {"markPx": "0"}]
    assert u.parse([meta, ctxs]) == {"BTC": (100000.0, 0.0000125, 30000.0)}
    assert u.parse(None) == {}


def test_no_hourly_reading_before_fifty_minutes_of_history():
    ev = feed([1.0] * 40 + [1.5])                   # +50% with 40 minutes seen: the 15-minute window only
    assert [e["context"] for e in ev] == ["+50% in 15 minutes"]
    u.reset()
    assert feed([1.0] * 10 + [1.5]) == []           # 10 minutes seen: no window yet


def test_shock_over_the_hour_high_then_critical():
    ev = feed([1.0] * 60 + [1.25])
    assert [(e["kind"], e["severity"], e["direction"]) for e in ev] == [("shock", "high", "up")]
    assert ev[0]["context"] == "+25% in the last hour" and ev[0]["symbol"] == "INIT/USDT"
    ev2 = u.tick({"INIT": (1.45, 0.0, 10_000_000.0)}, T0 + 61 * 60, {}, CFG)
    assert [(e["kind"], e["severity"]) for e in ev2] == [("shock", "critical")]   # escalation passes the cooldown


def test_fifteen_minute_shock():
    ev = feed([1.0] * 20 + [1.16])
    assert [(e["kind"], e["context"]) for e in ev] == [("shock", "+16% in 15 minutes")]


def test_swing_that_came_back():
    prices = [1.0] * 50 + [1.4, 1.35, 1.2, 1.1, 1.05, 1.04, 1.03, 1.03, 1.02, 1.02, 1.02]
    ev = feed(prices)
    swing = [e for e in ev if e["kind"] == "swing"]
    assert len(swing) == 1 and swing[0]["severity"] == "high"
    assert swing[0]["context"].startswith("Swung 40% within the hour, now +")


def test_funding_extreme_both_ways():
    ev = feed([1.0] * 3, funding=-0.0021)
    assert [(e["kind"], e["severity"], e["direction"]) for e in ev] == [("funding", "critical", "down")]
    assert ev[0]["context"] == "Funding -1,840% a year (-0.210% an hour)"
    u.reset()
    assert [e["severity"] for e in feed([1.0] * 3, funding=0.0011)] == ["high"]
    u.reset()
    assert feed([1.0] * 3, funding=0.0009) == []


def test_open_interest_raises_nothing():
    ev = feed([1.0] * 61, oi=[1_000_000.0] * 60 + [5_000_000.0])
    assert ev == []
    assert "oi" not in u._TYPE


def test_funding_of_300_percent_a_year_raises_nothing():
    assert feed([1.0] * 3, funding=3.0 / 8760) == [] and feed([1.0] * 3, funding=-3.0 / 8760) == []


def test_old_open_interest_events_are_dropped_on_load():
    import json, time
    now = time.time()
    u.PATH.write_text(json.dumps({"events": [{"kind": "oi", "timestamp": now, "dedup_key": "a"},
                                             {"kind": "funding", "timestamp": now, "dedup_key": "b"}], "last": {}}))
    u.load()
    assert [e["dedup_key"] for e in u.recent(24)] == ["b"]


def test_cooldown_and_the_24_hour_list():
    first = feed([1.0] * 3, funding=0.0012)
    assert len(first) == 1
    again = feed([1.0] * 30, funding=0.0012, start=T0 + 600)  # still extreme for half an hour: no repeat
    assert again == []
    assert u.tick({"INIT": (1.0, 0.0012, 10_000_000.0)}, T0 + CFG["cooldown_s"] + 60, {}, CFG) == []   # funding: a day
    later = u.tick({"INIT": (1.0, 0.0012, 10_000_000.0)}, T0 + CFG["funding_cooldown_s"] + 60, {}, CFG)
    assert len(later) == 1
    assert [e["timestamp"] for e in u.recent(24, now=T0 + CFG["funding_cooldown_s"] + 60)] == [later[0]["timestamp"]]
    assert len(u.recent(24, now=T0 + 3600)) == 1                          # the first, within its 24 hours
    assert u.recent(24, now=T0 + 3 * 86400) == []


def test_price_moves_cool_down_for_three_hours():
    assert len(feed([1.0] * 20 + [1.2])) == 1
    t = T0 + 20 * 60
    assert u.tick({"INIT": (1.0, 0.0, 10_000_000.0)}, t + 60, {}, CFG) == []
    u._hist["INIT"].clear()
    late = t + CFG["cooldown_s"]
    for i in range(20):
        u.tick({"INIT": (1.0, 0.0, 10_000_000.0)}, late + 60 * i, {}, CFG)
    assert len(u.tick({"INIT": (1.25, 0.0, 10_000_000.0)}, late + 60 * 20, {}, CFG)) == 1


def test_saved_and_loaded(tmp_path):
    feed([1.0] * 3, funding=-0.0015)
    u.save()
    kept = u.recent(24)
    u.reset()
    u.load()
    assert [e["dedup_key"] for e in u.recent(24)] == [e["dedup_key"] for e in kept]


def test_gate_capless_skips_the_cap_but_not_quiet_hours():
    st = ta._blank()
    st["settings"]["on"]["unusual"] = True
    st["settings"]["quiet"] = None
    st["settings"]["cap"] = 0                                   # cap already reached
    assert ta.gate(st, "unusual", "a", "x", None, T0) == "held"
    assert ta.gate(st, "unusual", "b", "x", None, T0, capless=True) == "send"
    st["settings"]["quiet"] = ["00:00", "23:59"]
    assert ta.gate(st, "unusual", "c", "x", None, T0, capless=True) == "held"


def test_unusual_category_on_by_default():
    assert ta.defaults()["on"]["unusual"] is True


def test_a_failed_send_is_kept_for_retry_and_not_marked_sent(monkeypatch):
    import asyncio
    st = ta._blank()
    st["settings"]["quiet"] = None
    monkeypatch.setattr(ta, "_load", lambda: st)
    monkeypatch.setattr(ta, "save", lambda: None)
    monkeypatch.setattr(ta, "default_chats", lambda: [1])
    sent = []

    async def deliver(chats, text):
        return len(sent) and 1                       # the first try fails (no bot yet), then it works
    async def deliver_ok(chats, text):
        sent.append(text)
        return 1
    ev = feed([1.0] * 3, funding=-0.0015)
    monkeypatch.setattr(ta, "_deliver", deliver)
    asyncio.run(u._notify(ev, now=T0 + 120))
    assert ev[0]["telegram"] == "nobody" and u._pending == ev
    assert not any(k.startswith("unusual:") for k in st["sent"])     # not marked: it can go out later
    monkeypatch.setattr(ta, "_deliver", deliver_ok)
    asyncio.run(u._notify(list(u._pending), now=T0 + 180))
    assert ev[0]["telegram"] == "sent" and u._pending == [] and len(sent) == 1
    assert sent[0].startswith("<b>INIT</b> · Funding -1,314% a year")
