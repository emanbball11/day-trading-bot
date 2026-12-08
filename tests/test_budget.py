from bot import journal, state


class FakeAPI:
    def __init__(self, positions):
        self._p = positions

    def account(self):
        return {"equity": "100000", "cash": "90000"}

    def positions(self):
        return self._p


def test_budget_tracks_starting_capital_plus_pnl(tmp_path, monkeypatch, cfg):
    monkeypatch.setattr(journal, "JOURNAL", tmp_path / "j.jsonl")
    monkeypatch.setattr(state, "EQUITY_LOG", tmp_path / "eq.json")
    journal.log("exited", symbol="A", pnl=20.0)
    api = FakeAPI([{"unrealized_pl": "-5", "cost_basis": "100"}])
    b = state.budget(cfg, api)
    assert b["virtual"]
    assert b["equity"] == 515.0          # 500 + 20 realized - 5 unrealized
    assert b["cash"] == 420.0            # 500 + 20 - 100 tied up in the position
    assert b["peak"] == 515.0
    assert b["day_open"] == 500.0        # no closes logged yet: starting capital


def test_budget_peak_day_open_and_5day_from_history(tmp_path, monkeypatch, cfg):
    monkeypatch.setattr(journal, "JOURNAL", tmp_path / "j.jsonl")
    monkeypatch.setattr(state, "EQUITY_LOG", tmp_path / "eq.json")
    for i, v in enumerate([500, 540, 530, 520, 510, 505]):
        state.record_equity(f"2026-11-{i + 1:02d}", v)
    b = state.budget(cfg, FakeAPI([]))
    assert b["peak"] == 540 and b["equity_5d_ago"] == 540 and b["day_open"] == 505
