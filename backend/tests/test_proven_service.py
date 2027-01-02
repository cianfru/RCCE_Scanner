import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

import hl_persistence as hp
import proven_service as ps
import proven_traders as rules

DAY = 86400
T0 = 1_800_000_000


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(hp, "_DB_PATH", str(tmp_path / "h.db"))
    monkeypatch.setattr(hp, "_conn", None)
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps({"reviewed": T0, "members": ["a", "b"], "readings": [
        [T0 - 40 * DAY, {"": [9, 9, 9, 9]}], [T0 - 4 * 3600, {"": [2, 0, 5e5, 0], "BTC": [2, 0, 5e5, 0]}]]}))
    monkeypatch.setattr(ps, "SEED", seed)
    monkeypatch.setattr(ps, "_candidates", [])
    monkeypatch.setattr(ps, "_body", None)
    yield tmp_path / "h.db"
    hp._writer.submit(lambda: None).result()


def state(**pos):
    return {"marginSummary": {"accountValue": "500000"}, "assetPositions": [
        {"position": {"coin": c, "szi": str(s), "positionValue": str(abs(s) * 100)}} for c, s in pos.items()]}


class Hyperliquid:
    def __init__(self, **answers):
        self.answers, self.asked = answers, []

    async def __call__(self, session, kind, address, weight=None, **more):
        self.asked.append((kind, address))
        v = self.answers.get(kind)
        return v(address) if callable(v) else v


def rows(path, sql):
    with sqlite3.connect(path) as c:
        return c.execute(sql).fetchall()


def test_the_first_start_takes_the_starting_list_once(db):
    async def go():
        for _ in range(2):
            s = ps.Service(Hyperliquid(), lambda: T0)
            await s.start()
        return s
    s = asyncio.run(go())
    assert s.members == {"a": 0, "b": 0} and s.reviewed == T0 and s.last == T0 - 4 * 3600
    assert len(rows(db, "SELECT * FROM proven_readings")) == 2 and len(rows(db, "SELECT * FROM proven_reviews")) == 1
    b = ps.body()
    assert b["traders"] == 2 and [r[0] for r in b["market"]] == [T0 - 4 * 3600] and b["rebuilt_until"] == T0 - 4 * 3600
    assert b["coins"] == {}                                                 # fewer than MIN_TRADERS hold it


def test_a_reading_takes_off_what_the_wallet_holds_and_asks_for_it_only_when_short(db):
    hl = Hyperliquid(clearinghouseState=lambda a: state(BTC=5000) if a == "a" else state(HYPE=-10000),
                     spotClearinghouseState={"balances": [{"coin": "HYPE", "total": "9000"}]}, delegatorSummary={"delegated": "0", "undelegated": "0", "totalPendingWithdrawal": "0"})
    now = [T0 + 3600]

    async def go():
        s = ps.Service(hl, lambda: now[0])
        await s.start()
        assert await s.read(None)
        n = len(hl.asked)
        now[0] += 3600
        assert s.due(now[0]) and await s.read(None)
        assert not s.due(now[0])
        await s.publish()
        return n
    first = asyncio.run(go())
    assert ("spotClearinghouseState", "a") not in hl.asked and ("delegatorSummary", "b") in hl.asked
    assert len(hl.asked) == first + 2                                       # the second hour: positions only
    assert ps.body()["market"][-1][1:] == [1, 0, 500000, 0]                 # b's short is covered for 90%
    assert ps.body()["rebuilt_until"] == T0 - 4 * 3600 and ps.body()["as_of"] == T0 + 7200


def test_a_reading_with_wallets_missing_is_not_stored(db):
    async def go():
        s = ps.Service(Hyperliquid(clearinghouseState=lambda a: state(BTC=5000) if a == "a" else None), lambda: T0 + 3600)
        await s.start()
        assert not await s.read(None)
        assert s.due(T0 + 3600)
    asyncio.run(go())
    assert len(rows(db, "SELECT * FROM proven_readings")) == 2


def test_the_review_leaves_out_nonstop_accounts_and_keeps_members_that_did_not_answer(db):
    wallet = lambda a, pnl: SimpleNamespace(address=a, account_value=1e6, all_time_pnl=pnl, month_volume=5e6)
    ps.note_leaderboard([wallet("a", 2e6), wallet("b", 3e6), wallet("c", 9e6), wallet("bot", 8e6), wallet("poor", 1e5)])
    assert [c.address for c in ps._candidates] == ["a", "b", "c", "bot"]
    t = (T0 - 20 * DAY) * 1000
    fills = lambda a: None if a == "b" else [{"time": t + i} for i in range(2000 if a == "bot" else 50)]

    async def go():
        s = ps.Service(Hyperliquid(clearinghouseState=lambda a: state(BTC=5000), userFillsByTime=fills), lambda: T0 + 30 * DAY)
        await s.start()
        assert await s.review(None)
        return s
    s = asyncio.run(go())
    assert s.members == {"a": 0, "b": 0, "c": 0} and s.reviewed == T0 + 30 * DAY
    assert rows(db, "SELECT size, joined, left_ FROM proven_reviews ORDER BY ts")[-1] == (3, 1, 0)


def test_a_write_that_fails_is_not_taken_as_stored(db):
    async def go():
        s = ps.Service(Hyperliquid(clearinghouseState=lambda a: state(BTC=5000)), lambda: T0 + 3600)
        await s.start()
        with pytest.raises(RuntimeError):
            await s._write(lambda c: c.execute("nonsense"))
        assert s.last == T0 - 4 * 3600
    asyncio.run(go())


def test_old_readings_thin_to_one_per_4h(db):
    now = T0 + 100 * DAY
    with sqlite3.connect(db) as c:
        for sql in ps._SCHEMA:
            c.execute(sql)
        base = (now - 60 * DAY) // ps.BAR_S * ps.BAR_S
        for h in range(8):
            ps._save_reading(c, base + h * 3600, {"": [1, 0, 1, 0]})
            ps._save_reading(c, now - h * 3600, {"": [1, 0, 1, 0]})
        ps._save_reading(c, now - 500 * DAY, {"": [1, 0, 1, 0]})
        ps._prune(c, now)
        left = [t for (t,) in c.execute("SELECT ts FROM proven_readings ORDER BY ts")]
    assert left[:2] == [base, base + ps.BAR_S] and len(left) == 10


def test_nonstop():
    d = 86_400_000
    assert rules.nonstop([i * 5 * d // 2000 for i in range(2000)])
    assert not rules.nonstop([i * 7 * d // 2000 for i in range(2000)]) and not rules.nonstop([0] * 1999)


def test_the_shipped_list_is_usable():
    s = json.loads((ps.Path(ps.__file__).parent / "seeds" / "proven_traders_seed.json").read_text())
    assert 150 <= len(s["members"]) <= 170 and all(a.startswith("0x") and len(a) == 42 for a in s["members"])
    ts = [t for t, _ in s["readings"]]
    assert ts == sorted(ts) and len(ts) > 170 and all("" in r for _, r in s["readings"])
