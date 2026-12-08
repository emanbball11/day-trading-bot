import json
from datetime import timedelta

from bot import executor, journal
from bot.risk import AccountState


class FakeAPI:
    def __init__(self, price, bid=None, ask=None):
        self.price, self.submitted = price, []
        self.quote = {"bp": bid or price - 0.01, "ap": ask or price + 0.01}

    def latest_trade(self, sym):
        return self.price

    def typical_spread_pct(self, sym):
        from bot.alpaca import spread_pct
        return spread_pct(self.quote)

    def submit_bracket(self, symbol, qty, limit_price, take_profit, stop_price, client_order_id):
        self.submitted.append((symbol, qty, limit_price, take_profit, stop_price, client_order_id))
        return {"id": f"id-{len(self.submitted)}", "client_order_id": client_order_id}


def setup(tmp_path, monkeypatch, cfg, price, age_minutes=2, **quote):
    prop_dir = tmp_path / "proposals"
    prop_dir.mkdir()
    monkeypatch.setattr(executor, "PROPOSALS", prop_dir)
    monkeypatch.setattr(executor, "REPO_PROPOSALS", prop_dir)
    monkeypatch.setattr(journal, "JOURNAL", tmp_path / "trades.jsonl")
    monkeypatch.setattr(journal, "HALT", tmp_path / "halt.json")
    monkeypatch.setattr(executor, "regime", lambda c, a: {"bull": True})
    monkeypatch.setattr(executor, "build", lambda c, a, r: AccountState(500, 500, [], 500, 500, 0, True, 500))
    now = executor.datetime.now(executor.ET)
    created = now - timedelta(minutes=age_minutes)
    idea = {"symbol": "XYZ", "sector": "Industrials", "entry": 20.0, "stop": 19.6, "conviction": 7,
            "skeptic_veto": False, "next_earnings": "2099-01-01", "thesis": "t", "target": 21.0, "style": "intraday"}
    (prop_dir / "p.json").write_text(json.dumps(
        {"id": created.strftime("%Y%m%d-%H%M"), "date": now.date().isoformat(), "created_at": created.isoformat(),
         "expires_at": (created + timedelta(minutes=10)).isoformat(),
         "trades": [{"idea": idea, "decision": {"approved": True}, "notes": {}}]}))
    return FakeAPI(price, **quote)


def test_places_two_legs_once(tmp_path, monkeypatch, cfg):
    api = setup(tmp_path, monkeypatch, cfg, 19.98)
    rep = executor.run(cfg, api)
    assert len(rep["placed"]) == 1 and len(api.submitted) == 2, rep
    assert all(s[5].startswith("dtb-") for s in api.submitted)
    assert rep["placed"][0]["style"] == "intraday"
    rep2 = executor.run(cfg, api)  # idempotent: journal remembers it
    assert rep2["placed"] == [] and len(api.submitted) == 2


def test_expired_proposal_ignored(tmp_path, monkeypatch, cfg):
    api = setup(tmp_path, monkeypatch, cfg, 19.98, age_minutes=11)
    assert executor.run(cfg, api)["placed"] == [] and api.submitted == []


def test_skips_when_price_ran(tmp_path, monkeypatch, cfg):
    api = setup(tmp_path, monkeypatch, cfg, 20.11)  # 0.55% above the limit
    rep = executor.run(cfg, api)
    assert rep["placed"] == [] and "ran more than" in rep["skipped"][0]["reason"]


def test_skips_wide_spread(tmp_path, monkeypatch, cfg):
    api = setup(tmp_path, monkeypatch, cfg, 19.98, bid=19.9, ask=20.0)  # 0.5% spread
    rep = executor.run(cfg, api)
    assert rep["placed"] == [] and "spread" in rep["skipped"][0]["reason"]


def test_halt_blocks(tmp_path, monkeypatch, cfg):
    api = setup(tmp_path, monkeypatch, cfg, 19.98)
    journal.set_halt("test")
    assert executor.run(cfg, api)["placed"] == []
