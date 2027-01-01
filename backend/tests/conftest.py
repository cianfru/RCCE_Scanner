import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture(autouse=True)
def _hl_budget_never_waits(monkeypatch):
    """Code under test that posts to Hyperliquid (through fakes) must not wait on the process's
    shared weight budget in real time; tests of the budget build their own with a fake clock."""
    import hl_calls
    monkeypatch.setattr(hl_calls, "budget", hl_calls.unlimited())


@pytest.fixture(autouse=True)
def _whole_market_file_in_tmp(tmp_path, monkeypatch):
    """The market-history job also writes the market as a whole (market_stretch.py): never into the project folder."""
    import market_stretch
    market_stretch.reset()
    monkeypatch.setattr(market_stretch, "_path", lambda: tmp_path / "market_stretch.npz")
    yield
    market_stretch.reset()
