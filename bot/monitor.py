"""Daily housekeeping: fills, exits, trailing stops, time stops and circuit breakers."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from . import journal
from .alpaca import Alpaca
from .indicators import atr
from .risk import trading_days_between
from .state import budget, record_equity

ET = ZoneInfo("America/New_York")
OPEN_STATUSES = ("new", "accepted", "pending_new", "partially_filled", "held", "accepted_for_bidding")


def _avg_fill(orders: list[dict]) -> tuple[float, float]:
    qty = sum(float(o["filled_qty"]) for o in orders)
    if qty == 0:
        return 0.0, 0.0
    return sum(float(o["filled_qty"]) * float(o["filled_avg_price"]) for o in orders) / qty, qty


def run(cfg: dict, api: Alpaca, dry_run: bool = False) -> dict:
    ex, cb = cfg["exits"], cfg["circuit_breakers"]
    now = datetime.now(ET)
    today = now.date()
    rep = {"date": str(today), "dry_run": dry_run, "alerts": [], "actions": [], "positions": []}

    def act(kind, **kw):
        rep["actions"].append({"action": kind, **kw})
        if not dry_run:
            journal.log(kind, **kw)

    positions = {p["symbol"]: p for p in api.positions()}
    open_orders = api.orders("open", nested=False)

    for sym, t in journal.open_trades().items():
        legs = [api.order_by_client_id(leg["client_order_id"]) for leg in t.get("legs", []) if leg.get("client_order_id")]
        legs = [l for l in legs if l]
        if not legs:
            continue
        # 1) entry fill or expiry; unfilled entries are only good for the day they are placed
        created = datetime.fromisoformat(legs[0]["created_at"].replace("Z", "+00:00")).astimezone(ET)
        expired = created.date() < today or now.hour >= 15
        unfilled = [l for l in legs if float(l.get("filled_qty") or 0) == 0 and l["status"] in OPEN_STATUSES]
        if expired and unfilled and any(float(l.get("filled_qty") or 0) > 0 for l in legs):
            for l in unfilled:  # one leg filled, the other didn't: keep the filled one, drop the rest
                if not dry_run:
                    api.cancel_order(l["id"])
        if not t.get("filled"):
            filled = [l for l in legs if float(l.get("filled_qty") or 0) > 0]
            if filled:
                px, _ = _avg_fill(filled)
                act("filled", symbol=sym, fill_price=round(px, 2), fill_date=filled[0]["filled_at"][:10])
                t.update(filled=True, fill_price=px, fill_date=filled[0]["filled_at"][:10])
            else:
                if expired:
                    for l in unfilled:
                        if not dry_run:
                            api.cancel_order(l["id"])
                    act("entry_expired", symbol=sym, reason="limit entry not filled the day it was placed")
                continue
        # 2) closed out (stop, target, or time exit)
        if sym not in positions:
            sells = [o for o in api.orders("closed", after=t["fill_date"], symbols=sym, nested=False)
                     if o["side"] == "sell" and float(o.get("filled_qty") or 0) > 0]
            px, q = _avg_fill(sells)
            if q == 0:
                rep["alerts"].append(f"{sym}: position gone but no sell fills found; check the broker")
                continue
            r_mult = (px - t["fill_price"]) / t["risk_per_share"] if t.get("risk_per_share") else None
            act("exited", symbol=sym, exit_price=round(px, 2), qty=q,
                pnl=round((px - t["fill_price"]) * q, 2), r_multiple=round(r_mult, 2) if r_mult is not None else None)
            continue
        # 3) still open: time stop, then breakeven and trailing stop
        pos = positions[sym]
        held_days = trading_days_between(date.fromisoformat(t["fill_date"]), today)
        info = {"symbol": sym, "qty": pos["qty"], "entry": t["fill_price"], "price": float(pos["current_price"]),
                "unrealized_pl": float(pos["unrealized_pl"]), "days_held": held_days}
        if held_days >= ex["max_hold_days"]:
            if not dry_run:
                for o in open_orders:
                    if o["symbol"] == sym:
                        api.cancel_order(o["id"])
                api.close_position(sym)
            act("time_exit", symbol=sym, days_held=held_days)
            continue
        if held_days >= ex["review_after_days"]:
            info["flag"] = f"held {held_days} trading days; review the thesis"
        bars = api.daily_bars([sym], days=60).get(sym, [])
        since = [b for b in bars if b["t"][:10] >= t["fill_date"]]
        stops = [o for o in open_orders if o["symbol"] == sym and o["type"] in ("stop", "stop_limit") and o["side"] == "sell"]
        if not stops or not since:
            if not stops:
                rep["alerts"].append(f"{sym}: no stop order found at the broker")
            rep["positions"].append(info)
            continue
        cur_stop = min(float(o["stop_price"]) for o in stops)
        R = t["risk_per_share"]
        high = max(b["h"] for b in since)
        close = bars[-1]["c"]
        new_stop = cur_stop
        if high >= t["fill_price"] + ex["breakeven_after_r"] * R:
            new_stop = max(new_stop, t["fill_price"])
            a = atr(bars)
            if a:
                new_stop = max(new_stop, close - ex["trail_atr_multiple"] * a)
        new_stop = round(min(new_stop, close * 0.99), 2)  # never place a stop at or above the price
        info["stop"] = cur_stop
        if new_stop > cur_stop + 0.01:
            if not dry_run:
                for o in stops:
                    api.replace_stop(o["id"], new_stop)
            act("stop_moved", symbol=sym, old_stop=cur_stop, new_stop=new_stop)
            info["stop"] = new_stop
        rep["positions"].append(info)

    # 4) circuit breakers
    b = budget(cfg, api)
    equity, peak, eq5 = b["equity"], b["peak"], b["equity_5d_ago"]
    dd = 100 * (1 - equity / peak) if peak else 0.0
    rep["account"] = {"bot_equity": equity, "bot_cash": b["cash"], "peak": peak, "drawdown_pct": round(dd, 2),
                      "brokerage_equity": b["real_equity"], "budget_mode": b["virtual"]}
    if not dry_run and now.hour >= 16:
        record_equity(str(today), equity)  # one closing value per day feeds peak and weekly-loss checks
    if dd >= cb["drawdown_kill_switch_pct"] and not journal.halted():
        reason = f"drawdown {dd:.1f}% hit the {cb['drawdown_kill_switch_pct']}% kill switch on {today}"
        if not dry_run:
            journal.set_halt(reason)
        rep["alerts"].append("KILL SWITCH: " + reason + ". No new trades until Ethan deletes live-state/state/halt.json.")
    elif dd >= cb["drawdown_halve_size_pct"]:
        rep["alerts"].append(f"Drawdown {dd:.1f}%: new positions are half size.")
    if eq5 and 100 * (equity / eq5 - 1) <= -cb["weekly_loss_pause_pct"]:
        rep["alerts"].append(f"Down {100 * (1 - equity / eq5):.1f}% over 5 days: new entries paused.")
    if not dry_run:
        journal.write_status(rep)
    return rep


def stats() -> dict:
    """Closed-trade statistics for the monthly review."""
    exits = [r for r in journal.read() if r["event"] == "exited"]
    rs = [r["r_multiple"] for r in exits if r.get("r_multiple") is not None]
    wins = [x for x in rs if x > 0]
    return {
        "closed_trades": len(exits),
        "win_rate_pct": round(100 * len(wins) / len(rs), 1) if rs else None,
        "average_r": round(sum(rs) / len(rs), 2) if rs else None,
        "total_pnl": round(sum(r.get("pnl", 0) for r in exits), 2),
        "best_r": max(rs) if rs else None,
        "worst_r": min(rs) if rs else None,
        "expired_entries": sum(1 for r in journal.read() if r["event"] == "entry_expired"),
        "skipped": sum(1 for r in journal.read() if r["event"] == "skipped"),
    }
