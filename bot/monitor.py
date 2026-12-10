"""Housekeeping, run every scan and every 5 minutes while anything is held.

Fills, entry expiry, exits, trailing stops, the 48-hour time exit, the daily loss stop, the
kill switch, and (from closeout()) the 3:45 PM close-out. Stops and take-profits rest at Alpaca
as bracket legs, so selling never waits for this code; it only moves stops up and handles time,
daily-stop and close-out exits.
"""
from __future__ import annotations

import time as _time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import journal
from .alpaca import Alpaca
from .config import parse_hhmm
from .indicators import atr
from .risk import daily_loss_pct, overnight_keepers, trailing_stop, AccountState
from .state import CLIENT_PREFIX, budget, daily_stop, record_equity, set_daily_stop

ET = ZoneInfo("America/New_York")
OPEN_STATUSES = ("new", "accepted", "pending_new", "partially_filled", "held", "accepted_for_bidding")


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _avg_fill(orders: list[dict]) -> tuple[float, float]:
    qty = sum(float(o["filled_qty"]) for o in orders)
    if qty == 0:
        return 0.0, 0.0
    return sum(float(o["filled_qty"]) * float(o["filled_avg_price"]) for o in orders) / qty, qty


def active(api: Alpaca) -> dict:
    """Is there anything for the 5-minute monitor to do? (positions or open bot orders)"""
    pos = [p["symbol"] for p in api.positions()]
    orders = [o for o in api.orders("open", nested=False) if (o.get("client_order_id") or "").startswith(CLIENT_PREFIX)]
    return {"active": bool(pos or orders), "positions": pos, "open_bot_orders": len(orders)}


def run(cfg: dict, api: Alpaca, dry_run: bool = False, now: datetime | None = None) -> dict:
    ex, cb, en = cfg["exits"], cfg["circuit_breakers"], cfg["entry"]
    now = now or datetime.now(ET)
    today = now.date()
    window_end = parse_hhmm(en["window_end"])
    rep = {"time": now.isoformat(timespec="seconds"), "dry_run": dry_run, "alerts": [], "actions": [], "positions": []}

    def act(kind, **kw):
        rep["actions"].append({"action": kind, **kw})
        if not dry_run:
            journal.log(kind, **kw)

    positions = {p["symbol"]: p for p in api.positions()}
    open_orders = api.orders("open", nested=False)
    trades = journal.open_trades()
    daily_cache: dict[str, list[dict]] = {}

    for sym in positions:
        if sym not in trades:
            rep["alerts"].append(f"{sym}: position at the broker that the bot's journal doesn't know about")

    for sym, t in trades.items():
        legs = [api.order_by_client_id(leg["client_order_id"]) for leg in t.get("legs", []) if leg.get("client_order_id")]
        legs = [l for l in legs if l and l.get("side", "buy") == "buy"]  # entries only (fractional stops are sells)
        if not legs:
            continue
        # 1) entry expiry: unfilled entries are good for entry_order_ttl_minutes, never past window_end
        created = _ts(legs[0]["created_at"]).astimezone(ET)
        expired = (now - created >= timedelta(minutes=en["entry_order_ttl_minutes"])
                   or created.date() < today or now.time() >= window_end)
        unfilled = [l for l in legs if float(l.get("filled_qty") or 0) == 0 and l["status"] in OPEN_STATUSES]
        if expired and unfilled and any(float(l.get("filled_qty") or 0) > 0 for l in legs):
            for l in unfilled:  # one leg filled, the other didn't: keep the filled one, drop the rest
                if not dry_run:
                    api.cancel_order(l["id"])
        if not t.get("filled"):
            filled = [l for l in legs if float(l.get("filled_qty") or 0) > 0]
            if filled:
                px, _ = _avg_fill(filled)
                ft = min(_ts(l["filled_at"]) for l in filled if l.get("filled_at"))
                act("filled", symbol=sym, fill_price=round(px, 2), fill_date=ft.astimezone(ET).date().isoformat(),
                    fill_time=ft.isoformat())
                t.update(filled=True, fill_price=px, fill_date=ft.astimezone(ET).date().isoformat(), fill_time=ft.isoformat())
            else:
                if expired:
                    for l in unfilled:
                        if not dry_run:
                            api.cancel_order(l["id"])
                    act("entry_expired", symbol=sym,
                        reason=f"limit entry not filled within {en['entry_order_ttl_minutes']} minutes")
                continue
        fill_time = _ts(t.get("fill_time") or (t["fill_date"] + "T14:30:00+00:00"))
        style = t.get("style", "intraday")
        # 2) closed out (stop, target, or a time/close-out exit)
        if sym not in positions:
            sells = [o for o in api.orders("closed", after=(fill_time - timedelta(minutes=1)).isoformat(),
                                           symbols=sym, nested=False)
                     if o["side"] == "sell" and float(o.get("filled_qty") or 0) > 0]
            px, q = _avg_fill(sells)
            if q == 0:
                rep["alerts"].append(f"{sym}: position gone but no sell fills found; check the broker")
                continue
            r_mult = (px - t["fill_price"]) / t["risk_per_share"] if t.get("risk_per_share") else None
            hours = (now.astimezone(timezone.utc) - fill_time).total_seconds() / 3600
            act("exited", symbol=sym, style=style, exit_price=round(px, 2), qty=q,
                pnl=round((px - t["fill_price"]) * q, 2), r_multiple=round(r_mult, 2) if r_mult is not None else None,
                hours_held=round(hours, 2))
            continue
        # 3) still open: 48-hour time exit, then breakeven and trailing stop
        pos = positions[sym]
        price = float(pos["current_price"])
        hours = (now.astimezone(timezone.utc) - fill_time).total_seconds() / 3600
        info = {"symbol": sym, "style": style, "qty": pos["qty"], "entry": t["fill_price"], "price": price,
                "unrealized_pl": float(pos["unrealized_pl"]), "hours_held": round(hours, 2)}
        if hours >= ex["swing"]["max_hold_hours"]:
            if not dry_run:
                api.flatten(sym)
            act("time_exit_48h", symbol=sym, hours_held=round(hours, 1))
            continue
        if hours >= ex["review_after_hours"]:
            info["flag"] = f"held {hours:.0f} hours; review"
        stops = [o for o in open_orders if o["symbol"] == sym and o["type"] in ("stop", "stop_limit") and o["side"] == "sell"]
        if t.get("fractional"):
            # No bracket for fractional shares: the take-profit is checked here, and the day stop is
            # (re)placed whenever it is missing or doesn't cover the whole position.
            target = t.get("target")
            if target and price >= target:
                if not dry_run:
                    api.flatten(sym)
                act("target_exit", symbol=sym, price=price, target=target)
                continue
            pos_qty = float(pos["qty"])
            if not stops or abs(sum(float(o["qty"]) for o in stops) - pos_qty) > 1e-6:
                level = max([float(o["stop_price"]) for o in stops] + [float(t.get("current_stop") or t["stop"])])
                new = None
                if not dry_run:
                    for o in stops:
                        api.cancel_order(o["id"])
                    for _ in range(10):  # the old stop must be gone before a new one can hold the shares
                        if not stops or not [o for o in api.orders("open", symbols=sym, nested=False) if o["side"] == "sell"]:
                            break
                        _time.sleep(0.5)
                    try:
                        new = api.submit_order(sym, pos_qty, "sell", "stop",
                                               f"{CLIENT_PREFIX}{t.get('proposal_id', 'x')}-{sym}-s{now:%H%M}",
                                               stop_price=level)
                    except Exception as e:  # noqa: BLE001  never leave a position without a stop
                        rep["alerts"].append(f"{sym}: could not place the fractional stop ({str(e)[:150]}); sold it")
                        api.flatten(sym)
                        act("no_stop_exit", symbol=sym, error=str(e)[:200])
                        continue
                act("stop_placed", symbol=sym, qty=pos_qty, stop=level)
                stops = [new] if new else [{"id": "dry-run", "stop_price": level, "qty": pos_qty}]
        if not stops:
            rep["alerts"].append(f"{sym}: no stop order found at the broker")
            rep["positions"].append(info)
            continue
        cur_stop = min(float(o["stop_price"]) for o in stops)
        info["stop"] = cur_stop
        try:
            b5 = api.intraday_bars([sym], fill_time - timedelta(hours=8)).get(sym, [])
        except Exception:  # noqa: BLE001
            b5 = []
        since = [b for b in b5 if _ts(b["t"]) >= fill_time - timedelta(minutes=5)]
        high = max([b["h"] for b in since] + [price])
        if sym not in daily_cache:
            daily_cache[sym] = [b for b in api.daily_bars([sym], days=40).get(sym, []) if b["t"][:10] < today.isoformat()]
        daily = daily_cache[sym]
        new_stop = trailing_stop(cfg, style, cur_stop, t["fill_price"], t.get("risk_per_share") or 0, high, price,
                                 atr(b5[-40:]) if len(b5) > 15 else None, atr(daily), daily[-1]["c"] if daily else price)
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
    dl = daily_loss_pct(AccountState(equity=equity, cash=0, positions=[], peak_equity=peak, equity_5d_ago=eq5,
                                     trades_today=0, regime_bull=True, equity_day_open=b["day_open"]))
    rep["account"] = {"bot_equity": equity, "bot_cash": b["cash"], "peak": peak, "drawdown_pct": round(dd, 2),
                      "day_open": b["day_open"], "today_pct": round(-dl, 2),
                      "brokerage_equity": b["real_equity"], "budget_mode": b["virtual"]}
    if not dry_run and now.hour >= 16:
        record_equity(str(today), equity)  # one closing value per day feeds the peak, daily and 5-day checks
    if dl >= cb["daily_loss_stop_pct"] and not daily_stop(today.isoformat()):
        reason = f"down {dl:.1f}% today, daily stop is {cb['daily_loss_stop_pct']}%"
        if not dry_run:
            set_daily_stop(today.isoformat(), reason)
        rep["alerts"].append("DAILY STOP: " + reason + ". No new entries today; intraday positions closed.")
        for sym, t in trades.items():
            if sym in positions and t.get("style", "intraday") == "intraday":
                if not dry_run:
                    api.flatten(sym)
                act("daily_stop_exit", symbol=sym)
    if dd >= cb["drawdown_kill_switch_pct"] and not journal.halted():
        reason = f"drawdown {dd:.1f}% hit the {cb['drawdown_kill_switch_pct']}% kill switch on {today}"
        if not dry_run:
            journal.set_halt(reason)
        rep["alerts"].append("KILL SWITCH: " + reason + ". No new trades until Ethan deletes live-state/state/halt.json.")
    elif dd >= cb["drawdown_halve_size_pct"]:
        rep["alerts"].append(f"Drawdown {dd:.1f}%: new positions are half size.")
    if eq5 and 100 * (equity / eq5 - 1) <= -cb["five_day_loss_pause_pct"]:
        rep["alerts"].append(f"Down {100 * (1 - equity / eq5):.1f}% over 5 days: new entries paused.")
    if not dry_run:
        journal.write_status(rep)
    return rep


def closeout(cfg: dict, api: Alpaca, dry_run: bool = False) -> dict:
    """3:45 PM: cancel unfilled entries, sell intraday positions, keep only swing positions that meet
    the overnight rules (in profit or flat, at most 2, at most 50% of bot equity)."""
    rep = {"time": datetime.now(ET).isoformat(timespec="seconds"), "dry_run": dry_run, "sold": [], "kept": [],
           "cancelled_entries": []}
    for o in api.orders("open", nested=True):
        if (o.get("client_order_id") or "").startswith(CLIENT_PREFIX) and o["side"] == "buy" \
                and float(o.get("filled_qty") or 0) == 0:
            if not dry_run:
                api.cancel_order(o["id"])
            rep["cancelled_entries"].append(o["symbol"])
    trades = journal.open_trades()
    positions = api.positions()
    holdings = [{"symbol": p["symbol"], "style": trades.get(p["symbol"], {}).get("style", "intraday"),
                 "market_value": abs(float(p["market_value"])), "unrealized_pl": float(p["unrealized_pl"])}
                for p in positions if p["symbol"] in trades]
    keep = overnight_keepers(cfg, budget(cfg, api, positions=positions)["equity"], holdings)
    for h in holdings:
        if h["symbol"] in keep:
            rep["kept"].append(h)
            continue
        reason = "intraday trade" if h["style"] == "intraday" else "swing trade failed the overnight rules"
        if not dry_run:
            api.flatten(h["symbol"])
            journal.log("intraday_closeout", symbol=h["symbol"], style=h["style"], reason=reason,
                        unrealized_pl=h["unrealized_pl"])
        rep["sold"].append({**h, "reason": reason})
    return rep


def stats() -> dict:
    """Closed-trade statistics for the reviews."""
    recs = journal.read()
    exits = [r for r in recs if r["event"] == "exited"]
    rs = [r["r_multiple"] for r in exits if r.get("r_multiple") is not None]
    wins = [x for x in rs if x > 0]
    by_style = {}
    for style in ("intraday", "swing"):
        sr = [r["r_multiple"] for r in exits if r.get("style", "intraday") == style and r.get("r_multiple") is not None]
        by_style[style] = {"trades": len(sr), "average_r": round(sum(sr) / len(sr), 2) if sr else None}
    hours = [r["hours_held"] for r in exits if r.get("hours_held") is not None]
    return {
        "closed_trades": len(exits),
        "win_rate_pct": round(100 * len(wins) / len(rs), 1) if rs else None,
        "average_r": round(sum(rs) / len(rs), 2) if rs else None,
        "total_pnl": round(sum(r.get("pnl", 0) for r in exits), 2),
        "best_r": max(rs) if rs else None,
        "worst_r": min(rs) if rs else None,
        "average_hours_held": round(sum(hours) / len(hours), 1) if hours else None,
        "by_style": by_style,
        "expired_entries": sum(1 for r in recs if r["event"] == "entry_expired"),
        "skipped": sum(1 for r in recs if r["event"] == "skipped"),
        "daily_stops": len({r["ts"][:10] for r in recs if r["event"] == "daily_stop_exit"}),
    }
