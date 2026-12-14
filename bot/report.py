"""End-of-day report: what the bot bought, sold, won, lost and holds."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import journal
from .alpaca import Alpaca
from .paths import DATA
from .monitor import stats
from .state import budget, regime

ET = ZoneInfo("America/New_York")


def _et_date(ts: str) -> str:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(ET).date().isoformat()


def build(cfg: dict, api: Alpaca) -> str:
    today = datetime.now(ET).date()
    b = budget(cfg, api)
    equity, peak = b["equity"], b["peak"]
    if b["virtual"]:
        from .state import _equity_log
        vals = list(_equity_log().values())
        last = vals[-1] if vals and list(_equity_log())[-1] != today.isoformat() else (vals[-2] if len(vals) > 1 else cfg["account"]["starting_capital"])
        start = float(cfg["account"]["starting_capital"])
    else:
        acct = api.account()
        last = float(acct.get("last_equity") or equity)
        eqs = [e for e in (api.portfolio_history("1A", "1D").get("equity") or []) if e]
        start = eqs[0] if eqs else equity
    acct = {"cash": b["cash"]}
    reg = regime(cfg, api)
    events = [r for r in journal.read() if _et_date(r["ts"]) == today.isoformat()]
    s = stats()

    L = [f"# Day trading bot daily report: {today:%A, %B %-d, %Y}", "",
         f"Mode: **{cfg['mode']}**, {'autonomous' if not cfg['require_approval'] else 'approval required'}.", "",
         "## Account", "",
         "| | Value |", "| --- | --- |",
         f"| Bot equity | ${equity:,.2f}" + (f" (budget mode: started with ${start:,.0f}; brokerage shows ${b['real_equity']:,.0f})" if b["virtual"] else "") + " |",
         f"| Today | {'+' if equity >= last else '-'}${abs(equity - last):,.2f} ({100 * (equity / last - 1):+.2f}%) |" if last else "| Today | n/a |",
         f"| Since start | {'+' if equity >= start else '-'}${abs(equity - start):,.2f} ({100 * (equity / start - 1):+.2f}%) |",
         f"| Bot cash | ${float(acct['cash']):,.2f} |",
         f"| Drawdown from peak | {100 * (1 - equity / peak):.1f}% (kill switch at {cfg['circuit_breakers']['drawdown_kill_switch_pct']}%) |",
         f"| Today vs daily stop | {100 * (equity / b['day_open'] - 1):+.2f}% (daily stop at -{cfg['circuit_breakers']['daily_loss_stop_pct']}%) |" if b.get("day_open") else "| Today vs daily stop | n/a |",
         f"| Market regime | {'Bullish' if reg['bull'] else 'Bearish'}: SPY {reg['close']} vs 200-day {reg['sma']}, max {reg['max_positions']} positions |",
         ""]
    halt = journal.halted()
    if halt:
        L += [f"**KILL SWITCH ON:** {halt}. No new trades until state/halt.json is deleted.", ""]
    from .state import daily_stop
    ds = daily_stop(today.isoformat())
    if ds:
        L += [f"**DAILY STOP HIT:** {ds}. No new entries for the rest of the day.", ""]

    def section(title, rows):
        nonlocal L
        L += [f"## {title}", ""] + (rows or ["None today."]) + [""]

    bought = [f"- **{e['symbol']}** ({e.get('style', 'intraday')}): {e['qty']:g}{' fractional' if e.get('fractional') else ''} shares, limit ${e['entry']}, stop ${e['stop']}, "
              f"max loss ${e['risk_dollars']}. {e.get('thesis', '')}" for e in events if e["event"] == "submitted"]
    filled = [f"- **{e['symbol']}** filled at ${e['fill_price']}" for e in events if e["event"] == "filled"]
    section("Bought", bought + filled)
    closed = []
    for e in events:
        if e["event"] == "exited":
            word = "Won" if e["pnl"] > 0 else "Lost" if e["pnl"] < 0 else "Flat"
            rm = f"{e['r_multiple']:+.2f}R" if e.get("r_multiple") is not None else "R n/a"
            closed.append(f"- **{e['symbol']}**: {word} ${abs(e['pnl']):,.2f} "
                          f"({rm}), sold {e['qty']:g} at ${e['exit_price']}"
                          + (f" after {e['hours_held']:.1f} hours" if e.get("hours_held") is not None else ""))
        elif e["event"] == "time_exit_48h":
            closed.append(f"- **{e['symbol']}**: sold at the 48-hour time limit")
        elif e["event"] == "intraday_closeout":
            closed.append(f"- **{e['symbol']}**: sold at the 3:45 PM close-out ({e.get('reason', '')})")
        elif e["event"] == "target_exit":
            closed.append(f"- **{e['symbol']}**: sold at its target ${e['target']} (fractional position)")
        elif e["event"] == "daily_stop_exit":
            closed.append(f"- **{e['symbol']}**: sold by the daily loss stop")
        elif e["event"] == "manual_exit":
            closed.append(f"- **{e['symbol']}**: sold on news ({e.get('reason', '')})")
    section("Sold", closed)
    other = [f"- {e['symbol']}: stop raised {e['old_stop']} to {e['new_stop']}" for e in events if e["event"] == "stop_moved"]
    other += [f"- {e['symbol']}: entry not filled, cancelled" for e in events if e["event"] == "entry_expired"]
    other += [f"- {e['symbol']}: skipped ({e['reason']})" for e in events if e["event"] == "skipped"]
    section("Other activity", other)

    open_t = journal.open_trades()
    stops: dict[str, float] = {}
    for o in api.orders("open", nested=False):
        if o["side"] == "sell" and o["type"] in ("stop", "stop_limit"):
            stops[o["symbol"]] = min(stops.get(o["symbol"], 1e18), float(o["stop_price"]))
    rows = []
    for p in api.positions():
        sym = p["symbol"]
        t = open_t.get(sym, {})
        hrs = (f"{(datetime.now(timezone.utc) - datetime.fromisoformat(t['fill_time'].replace('Z', '+00:00'))).total_seconds() / 3600:.1f}"
               if t.get("fill_time") else "?")
        style = t.get("style", "?")
        rows.append(f"| {sym} | {float(p['qty']):g} | ${float(p['avg_entry_price']):,.2f} | ${float(p['current_price']):,.2f} "
                    f"| {'+' if float(p['unrealized_pl']) >= 0 else '-'}${abs(float(p['unrealized_pl'])):,.2f} "
                    f"({100 * float(p['unrealized_plpc']):+.1f}%) | {('$%.2f' % stops[sym]) if sym in stops else 'NONE'} | {style} | {hrs} |")
    L += ["## Holding", ""]
    L += (["Held overnight (swing trades that met the overnight rules):", "",
           "| Symbol | Shares | Entry | Price | Unrealized | Stop | Style | Hours held |",
           "| --- | --- | --- | --- | --- | --- | --- | --- |"] + rows) if rows else ["No open positions (nothing held overnight)."]
    L += [""]

    scans = [e for e in events if e["event"] == "scan"]
    reviewed = sum(len(e.get("symbols", [])) for e in events if e["event"] == "scan_reviewed")
    L += ["## Scanning", "",
          f"{len(scans)} scans today; {reviewed} names reviewed by the agents; "
          f"{sum(1 for e in events if e['event'] == 'submitted')} trades placed." if scans else "No scans logged today.", ""]
    gf = DATA / "reviews" / f"grades-{today.isoformat()}.json"
    if gf.exists():  # written by `python -m bot grade` just before the report
        g = json.loads(gf.read_text())["summary"]
        L += ["## Hindsight check", "",
              f"Replaying today's 5-minute bars: of {g['rejected_ideas']} rejected ideas, {g['rejected_that_would_have_won']} "
              f"would have won and {g['rejected_that_would_have_lost']} would have lost. Of {g['candidates']} screen "
              f"candidates bought blind with the screen's stop and target, {g['candidates_target_first']} hit the target, "
              f"{g['candidates_stopped']} were stopped (average {g['candidates_avg_r']}R). "
              f"Details in reviews/grades-{today.isoformat()}.md; lessons in lessons.md.", ""]
    L += ["## All-time record", "",
          f"{s['closed_trades']} closed trades" + (f", {s['win_rate_pct']}% winners, average {s['average_r']:+.2f}R, "
                                                    f"total ${s['total_pnl']:,.2f}, average hold {s['average_hours_held']} hours" if s["closed_trades"] else ""), "",
          "_Paper trading. Not financial advice._"]
    md = "\n".join(L) + "\n"
    out = DATA / "reports" / f"{today.isoformat()}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md)
    return md
