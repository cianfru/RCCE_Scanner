import proven_traders as pt
from proven_traders import Candidate


def cand(a, pnl=2e6, **k):
    return Candidate(**{"address": a, "account": 1e6, "all_time_pnl": pnl, "month_volume": 5e6, "perp_equity": 2e5, "n_positions": 3, **k})


def test_who_passes():
    assert pt.passes(cand("a"))
    assert pt.passes(cand("a", perp_equity=0, largest_position=150_000))       # cash kept on spot, a real perp position
    for bad in ({"pnl": 9e5}, {"account": 4e5}, {"month_volume": 0}, {"month_volume": 2e8}, {"perp_equity": 5e4}, {"n_positions": 26}):
        assert not pt.passes(cand("a", **bad)), bad


def test_a_member_leaves_only_after_two_failed_reviews_in_a_row():
    first = pt.review({}, [cand("a"), cand("b")])
    assert first == {"a": 0, "b": 0}
    once = pt.review(first, [cand("a")])
    assert once == {"a": 0, "b": 1}
    assert pt.review(once, [cand("a"), cand("b")]) == {"a": 0, "b": 0}
    assert pt.review(once, [cand("a")]) == {"a": 0}


def test_a_better_newcomer_waits_for_a_free_place():
    assert pt.review({"a": 0, "b": 0}, [cand("a"), cand("b"), cand("c", 9e6)], size=2) == {"a": 0, "b": 0}
    assert pt.review({"a": 0, "b": 1}, [cand("a"), cand("c", 9e6), cand("d", 3e6)], size=2) == {"a": 0, "c": 0}


def test_small_positions_and_covered_shorts_are_not_counted():
    b = pt.book([("BTC", 1, 90_000.0), ("ETH", -100, 3_000.0), ("HYPE", -10_000, 30.0), ("SOL", -5_000, 100.0)],
                {"HYPE": 9_000, "SOL": 1_000, "BTC": 5})
    assert b == {"ETH": -300_000.0, "SOL": -400_000.0}


def test_tally_counts_each_trader_once_for_the_market():
    t = pt.tally([{"BTC": 500_000.0, "ETH": -200_000.0}, {"BTC": -300_000.0}, {}])
    assert t[""] == [1, 1, 500_000.0, 500_000.0]
    assert t["BTC"] == [1, 1, 500_000.0, 300_000.0] and t["ETH"] == [0, 1, 0.0, 200_000.0]


def test_size_at_reads_the_position_before_the_next_fill():
    fills = [(100, 0.0), (200, 5.0), (300, 8.0)]
    assert [pt.size_at(fills, 2.0, t) for t in (50, 100, 150, 250, 300, 999)] == [0.0, 5.0, 5.0, 8.0, 2.0, 2.0]
    assert pt.size_at([], 7.0, 1) == 7.0
