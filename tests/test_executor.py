import json

from bot import executor, journal
from bot.risk import AccountState


class FakeAPI:
    def __init__(self, price):
        self.price, self.submitted = price, []

    def latest_trade(self, sym):
        return self.price

    def submit_bracket(self, symbol, qty, limit_price, take_profit, stop_price, client_order_id):
        self.submitted.append((symbol, qty, limit_price, take_profit, stop_price, client_order_id))
        return {"id": f"id-{len(self.submitted)}", "client_order_id": client_order_id}


def setup(tmp_path, monkeypatch, cfg, price):
    prop_dir = tmp_path / "proposals"
    prop_dir.mkdir()
    monkeypatch.setattr(executor, "PROPOSALS", prop_dir)
    monkeypatch.setattr(executor, "REPO_PROPOSALS", prop_dir)
    monkeypatch.setattr(journal, "JOURNAL", tmp_path / "trades.jsonl")
    monkeypatch.setattr(journal, "HALT", tmp_path / "halt.json")
    monkeypatch.setattr(executor, "regime", lambda c, a: {"bull": True})
    monkeypatch.setattr(executor, "build", lambda c, a, r: AccountState(500, 500, [], 500, 500, 0, True))
    today = executor.datetime.now(executor.ET).date().isoformat()
    idea = {"symbol": "XYZ", "sector": "Industrials", "entry": 40.0, "stop": 36.8, "conviction": 8,
            "skeptic_veto": False, "next_earnings": "2099-01-01", "thesis": "t", "target": 48.0}
    (prop_dir / f"{today}.json").write_text(json.dumps(
        {"date": today, "trades": [{"idea": idea, "decision": {"approved": True}, "notes": {}}]}))
    return FakeAPI(price)


def test_places_two_legs_once(tmp_path, monkeypatch, cfg):
    api = setup(tmp_path, monkeypatch, cfg, 39.9)
    rep = executor.run(cfg, api)
    assert len(rep["placed"]) == 1 and len(api.submitted) == 2
    assert all(s[5].startswith("swb-") for s in api.submitted)
    rep2 = executor.run(cfg, api)  # idempotent: journal remembers it
    assert rep2["placed"] == [] and len(api.submitted) == 2


def test_skips_when_price_ran(tmp_path, monkeypatch, cfg):
    api = setup(tmp_path, monkeypatch, cfg, 41.0)
    rep = executor.run(cfg, api)
    assert rep["placed"] == [] and "ran more than" in rep["skipped"][0]["reason"]


def test_halt_blocks(tmp_path, monkeypatch, cfg):
    api = setup(tmp_path, monkeypatch, cfg, 39.9)
    journal.set_halt("test")
    assert executor.run(cfg, api)["placed"] == []
