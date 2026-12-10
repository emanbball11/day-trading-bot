from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bot import journal, monitor, state
from bot.__main__ import tick

ET = ZoneInfo("America/New_York")


class FakeAPI:
    def __init__(self, positions=(), orders=(), legs=None):
        self._p, self._o, self.legs = list(positions), list(orders), legs or {}
        self.flattened, self.cancelled = [], []

    def positions(self):
        return self._p

    def account(self):
        return {"equity": "500", "cash": "500"}

    def orders(self, status="open", **kw):
        return self._o if status == "open" else []

    def order_by_client_id(self, cid):
        return self.legs.get(cid)

    def cancel_order(self, oid):
        self.cancelled.append(oid)

    def flatten(self, sym):
        self.flattened.append(sym)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def patch(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "JOURNAL", tmp_path / "j.jsonl")
    monkeypatch.setattr(journal, "STATUS", tmp_path / "status.json")
    monkeypatch.setattr(state, "EQUITY_LOG", tmp_path / "eq.json")
    monkeypatch.setattr(state, "DAILY_STOP", tmp_path / "ds.json")


def submitted(sym, style):
    journal.log("submitted", symbol=sym, style=style, entry=20, stop=19.6, qty=2, risk_per_share=0.4,
                legs=[{"leg": "a", "client_order_id": f"dtb-x-{sym}-a"}])


def test_closeout_sells_intraday_and_losing_swing(tmp_path, monkeypatch, cfg):
    patch(tmp_path, monkeypatch)
    for s, st in (("A", "intraday"), ("B", "swing"), ("C", "swing")):
        submitted(s, st)
        journal.log("filled", symbol=s, fill_price=20, fill_date="2026-12-07", fill_time="2026-12-07T15:00:00+00:00")
    pos = [{"symbol": "A", "market_value": "40", "unrealized_pl": "1", "cost_basis": "40"},
           {"symbol": "B", "market_value": "42", "unrealized_pl": "2", "cost_basis": "40"},
           {"symbol": "C", "market_value": "39", "unrealized_pl": "-1", "cost_basis": "40"}]
    entry = {"id": "o1", "symbol": "D", "side": "buy", "filled_qty": "0", "client_order_id": "dtb-x-D-a"}
    api = FakeAPI(pos, [entry])
    rep = monitor.closeout(cfg, api)
    assert sorted(api.flattened) == ["A", "C"]
    assert [k["symbol"] for k in rep["kept"]] == ["B"]
    assert api.cancelled == ["o1"]
    assert sum(1 for r in journal.read() if r["event"] == "intraday_closeout") == 2


def test_unfilled_entry_expires_after_10_minutes(tmp_path, monkeypatch, cfg):
    patch(tmp_path, monkeypatch)
    submitted("A", "intraday")
    now = datetime(2026, 12, 8, 10, 30, tzinfo=ET)
    leg = {"id": "L1", "created_at": iso(now - timedelta(minutes=11)), "filled_qty": "0", "status": "new"}
    api = FakeAPI(legs={"dtb-x-A-a": leg})
    rep = monitor.run(cfg, api, now=now)
    assert api.cancelled == ["L1"]
    assert rep["actions"][0]["action"] == "entry_expired"


def test_daily_stop_closes_intraday(tmp_path, monkeypatch, cfg):
    patch(tmp_path, monkeypatch)
    submitted("A", "intraday")
    journal.log("filled", symbol="A", fill_price=20, fill_date="2026-12-08", fill_time="2026-12-08T15:00:00+00:00")
    journal.log("exited", symbol="Z", pnl=-30.0)  # bot equity 470 vs 500 at the open: -6%
    now = datetime(2026, 12, 8, 11, 0, tzinfo=ET)
    leg = {"id": "L1", "created_at": "2026-12-08T14:55:00Z", "filled_qty": "2", "filled_avg_price": "20",
           "filled_at": "2026-12-08T15:00:00Z", "status": "filled"}
    pos = [{"symbol": "A", "qty": "2", "current_price": "20", "market_value": "40", "unrealized_pl": "0", "cost_basis": "40"}]
    stop = {"id": "S1", "symbol": "A", "type": "stop", "side": "sell", "stop_price": "19.6"}
    api = FakeAPI(pos, [stop], {"dtb-x-A-a": leg})
    monkeypatch.setattr(api, "intraday_bars", lambda *a, **k: {}, raising=False)
    monkeypatch.setattr(api, "daily_bars", lambda *a, **k: {}, raising=False)
    rep = monitor.run(cfg, api, now=now)
    assert any("DAILY STOP" in a for a in rep["alerts"])
    assert api.flattened == ["A"]
    assert state.daily_stop(now.date().isoformat())


def test_tick_slots(tmp_path, monkeypatch, cfg):
    import bot.__main__ as m
    monkeypatch.setattr(m, "DATA", tmp_path)
    t = lambda h, mi: tick(cfg, 57, datetime(2026, 12, 8, h, mi, tzinfo=ET), sleep=lambda s: None)
    assert t(9, 38)["slot"] == "scan"            # 9:40
    assert t(9, 42)["slot"] == "monitor"         # 9:45
    (tmp_path / "state" / "tick_session.json").unlink()
    assert t(15, 16)["slot"] == "monitor"        # 15:20 is past the entry window
    (tmp_path / "state" / "tick_session.json").unlink()
    assert t(15, 43)["slot"] == "done"           # close-out time


class FracMonAPI(FakeAPI):
    def __init__(self, price, stops):
        pos = [{"symbol": "BIG", "qty": "0.5", "current_price": str(price), "market_value": str(price / 2),
                "unrealized_pl": "0", "cost_basis": "200"}]
        leg = {"id": "B1", "side": "buy", "created_at": "2026-12-08T15:00:00Z", "filled_qty": "0.5",
               "filled_avg_price": "400", "filled_at": "2026-12-08T15:00:30Z", "status": "filled"}
        super().__init__(pos, stops, {"dtb-x-BIG-f": leg})
        self.sent = []

    def submit_order(self, symbol, qty, side, type_, cid, limit_price=None, stop_price=None, time_in_force="day"):
        self.sent.append((symbol, qty, side, type_, stop_price))
        return {"id": "S9", "stop_price": str(stop_price), "qty": str(qty)}

    def intraday_bars(self, *a, **k):
        return {}

    def daily_bars(self, *a, **k):
        return {}


def frac_trade():
    journal.log("submitted", symbol="BIG", style="intraday", entry=400, stop=392, qty=0.5, risk_per_share=8,
                fractional=True, target=416, proposal_id="x", legs=[{"leg": "f", "client_order_id": "dtb-x-BIG-f"}])


def test_fractional_target_exit(tmp_path, monkeypatch, cfg):
    patch(tmp_path, monkeypatch)
    frac_trade()
    api = FracMonAPI(417, [{"id": "S1", "symbol": "BIG", "type": "stop", "side": "sell", "stop_price": "392", "qty": "0.5"}])
    rep = monitor.run(cfg, api, now=datetime(2026, 12, 8, 11, 0, tzinfo=ET))
    assert api.flattened == ["BIG"] and any(a["action"] == "target_exit" for a in rep["actions"])


def test_fractional_missing_stop_is_placed(tmp_path, monkeypatch, cfg):
    patch(tmp_path, monkeypatch)
    frac_trade()
    api = FracMonAPI(401, [])
    rep = monitor.run(cfg, api, now=datetime(2026, 12, 8, 11, 0, tzinfo=ET))
    assert api.sent == [("BIG", 0.5, "sell", "stop", 392.0)]
    assert not any("no stop" in a for a in rep["alerts"])
