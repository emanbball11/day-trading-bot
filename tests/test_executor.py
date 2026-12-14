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
    monkeypatch.setattr(executor, "fractionable", lambda a: {"XYZ", "BIG"})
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


class FracAPI(FakeAPI):
    def __init__(self, price, fill="filled"):
        super().__init__(price)
        self.orders_sent, self.fill, self.cancelled = [], fill, []

    def submit_order(self, symbol, qty, side, type_, client_order_id, limit_price=None, stop_price=None,
                     time_in_force="day"):
        self.orders_sent.append((symbol, qty, side, type_, limit_price, stop_price, client_order_id))
        return {"id": f"o{len(self.orders_sent)}", "client_order_id": client_order_id}

    def order_by_client_id(self, cid):
        if self.fill == "filled":
            return {"id": "o1", "status": "filled", "filled_qty": "0.5"}
        if self.fill == "partial":
            return {"id": "o1", "status": "partially_filled", "filled_qty": "0.2"}
        return {"id": "o1", "status": "new", "filled_qty": "0"}

    def cancel_order(self, oid):
        self.cancelled.append(oid)


def frac_setup(tmp_path, monkeypatch, cfg, fill):
    cfg["account"]["fractional"] = {"enabled": True, "min_cost": 10}
    cfg["exits"].pop("late_first_target_r", None)  # the test runs at any time of day; late targets tested in test_risk
    setup(tmp_path, monkeypatch, cfg, 399.9)
    p = next((tmp_path / "proposals").glob("*.json"))
    data = json.loads(p.read_text())
    data["trades"][0]["idea"].update(symbol="BIG", entry=400.0, stop=392.0, target=420.0)
    p.write_text(json.dumps(data))
    return FracAPI(399.9, fill)


def test_fractional_buy_then_day_stop(tmp_path, monkeypatch, cfg):
    api = frac_setup(tmp_path, monkeypatch, cfg, "filled")
    rep = executor.run(cfg, api, wait_s=0)
    assert api.submitted == []  # no bracket
    buy, stop = api.orders_sent
    assert buy[:4] == ("BIG", 0.5, "buy", "limit") and buy[4] == 400.0
    assert stop[:4] == ("BIG", 0.5, "sell", "stop") and stop[5] == 392.0
    rec = rep["placed"][0]
    assert rec["fractional"] and rec["target"] == 416.0


def test_fractional_partial_fill_cancels_rest_and_covers_filled(tmp_path, monkeypatch, cfg):
    api = frac_setup(tmp_path, monkeypatch, cfg, "partial")
    executor.run(cfg, api, wait_s=0)
    assert api.cancelled == ["o1"]
    assert api.orders_sent[1][1] == 0.2


def test_fractional_unfilled_leaves_stop_to_monitor(tmp_path, monkeypatch, cfg):
    api = frac_setup(tmp_path, monkeypatch, cfg, "none")
    rep = executor.run(cfg, api, wait_s=0)
    assert len(api.orders_sent) == 1 and len(rep["placed"]) == 1
