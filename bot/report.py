"""End-of-day report: what the bot bought, sold, won, lost and holds."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import journal
from .alpaca import Alpaca
from .paths import DATA
from .monitor import stats
from .risk import trading_days_between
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

    L = [f"# Trading bot daily report: {today:%A, %B %-d, %Y}", "",
         f"Mode: **{cfg['mode']}**, {'autonomous' if not cfg['require_approval'] else 'approval required'}.", "",
         "## Account", "",
         "| | Value |", "| --- | --- |",
         f"| Bot equity | ${equity:,.2f}" + (f" (budget mode: started with ${start:,.0f}; brokerage shows ${b['real_equity']:,.0f})" if b["virtual"] else "") + " |",
         f"| Today | {'+' if equity >= last else '-'}${abs(equity - last):,.2f} ({100 * (equity / last - 1):+.2f}%) |" if last else "| Today | n/a |",
         f"| Since start | {'+' if equity >= start else '-'}${abs(equity - start):,.2f} ({100 * (equity / start - 1):+.2f}%) |",
         f"| Bot cash | ${float(acct['cash']):,.2f} |",
         f"| Drawdown from peak | {100 * (1 - equity / peak):.1f}% (kill switch at {cfg['circuit_breakers']['drawdown_kill_switch_pct']}%) |",
         f"| Market regime | {'Bullish' if reg['bull'] else 'Bearish'}: SPY {reg['close']} vs 200-day {reg['sma']}, max {reg['max_positions']} positions |",
         ""]
    halt = journal.halted()
    if halt:
        L += [f"**KILL SWITCH ON:** {halt}. No new trades until state/halt.json is deleted.", ""]

    def section(title, rows):
        nonlocal L
        L += [f"## {title}", ""] + (rows or ["None today."]) + [""]

    bought = [f"- **{e['symbol']}**: {e['qty']} shares, limit ${e['entry']}, stop ${e['stop']}, "
              f"max loss ${e['risk_dollars']}. {e.get('thesis', '')}" for e in events if e["event"] == "submitted"]
    filled = [f"- **{e['symbol']}** filled at ${e['fill_price']}" for e in events if e["event"] == "filled"]
    section("Bought", bought + filled)
    closed = []
    for e in events:
        if e["event"] == "exited":
            word = "Won" if e["pnl"] > 0 else "Lost" if e["pnl"] < 0 else "Flat"
            closed.append(f"- **{e['symbol']}**: {word} ${abs(e['pnl']):,.2f} "
                          f"({e['r_multiple']:+.2f}R), sold {e['qty']:g} at ${e['exit_price']}")
        elif e["event"] == "time_exit":
            closed.append(f"- **{e['symbol']}**: closed after {e['days_held']} trading days (time limit)")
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
        days = trading_days_between(datetime.fromisoformat(t["fill_date"]).date(), today) if t.get("fill_date") else "?"
        rows.append(f"| {sym} | {float(p['qty']):g} | ${float(p['avg_entry_price']):,.2f} | ${float(p['current_price']):,.2f} "
                    f"| {'+' if float(p['unrealized_pl']) >= 0 else '-'}${abs(float(p['unrealized_pl'])):,.2f} "
                    f"({100 * float(p['unrealized_plpc']):+.1f}%) | {('$%.2f' % stops[sym]) if sym in stops else 'NONE'} | {days} |")
    L += ["## Holding", ""]
    L += (["| Symbol | Shares | Entry | Price | Unrealized | Stop | Days held |",
           "| --- | --- | --- | --- | --- | --- | --- |"] + rows) if rows else ["No open positions."]
    L += [""]

    scans = [e for e in events if e["event"] == "scan"]
    reviewed = sum(len(e.get("symbols", [])) for e in events if e["event"] == "scan_reviewed")
    L += ["## Scanning", "",
          f"{len(scans)} scans today; {reviewed} new names reviewed by the agents." if scans else "No scans logged today.", ""]
    L += ["## All-time record", "",
          f"{s['closed_trades']} closed trades" + (f", {s['win_rate_pct']}% winners, average {s['average_r']:+.2f}R, "
                                                    f"total ${s['total_pnl']:,.2f}" if s["closed_trades"] else ""), "",
          "_Paper trading. Not financial advice._"]
    md = "\n".join(L) + "\n"
    out = DATA / "reports" / f"{today.isoformat()}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md)
    return md
