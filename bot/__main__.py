"""Command line entry point: python -m bot <command>."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import catalysts, config, executor, grade, journal, lessons, monitor, proposals, report, reviewed, screen
from .alpaca import Alpaca
from .config import ROOT
from .paths import DATA
from .indicators import daily_summary, intraday_summary
from .risk import daily_loss_pct, drawdown_pct, max_positions, portfolio_gates
from .state import build, regime, universe

ET = ZoneInfo("America/New_York")


def out(obj) -> None:
    json.dump(obj, sys.stdout, indent=2, default=str)
    sys.stdout.write("\n")


def symbol_data(cfg: dict, api: Alpaca, symbols: list[str]) -> dict:
    """Daily context plus today's intraday picture for each symbol."""
    from datetime import timezone
    now = datetime.now(ET)
    today = now.date().isoformat()
    uni = universe(cfg)
    hist = api.daily_bars(symbols, days=cfg["data"]["history_days"])
    snaps = api.snapshots(symbols)
    res = {}
    for s in symbols:
        d = daily_summary([b for b in hist.get(s, []) if b["t"][:10] < today], cfg["data"].get("min_history_bars", 60))
        if not d:
            res[s] = {"error": "not enough daily history"}
            continue
        price = float(((snaps.get(s) or {}).get("latestTrade") or {}).get("p") or d["prior_close"])
        start = datetime.fromisoformat(d["prior_date"]).replace(hour=9, minute=30, tzinfo=ET)
        b5 = api.intraday_bars([s], start.astimezone(timezone.utc)).get(s, [])
        i = intraday_summary(b5, today, price, d, cfg["entry"].get("opening_range_minutes", 15))
        res[s] = {"daily": d, "intraday": i or {"note": "no regular-session bars today yet", "price": price},
                  "sector": uni.get(s, {}).get("sector", "Unknown"),
                  "asset_type": uni.get(s, {}).get("asset_type", "stock")}
    return res


def tick(cfg: dict, session_minutes: int, now: datetime | None = None, sleep=None) -> dict:
    """Sleep until the next 5-minute mark of this session, then name the slot.

    scan: 10-minute marks inside the entry window. monitor: the other 5-minute marks from 9:30 to the
    close-out. done: the session (started by the first tick, session_minutes long) is over, or the
    market day is.
    """
    import time as _time
    from datetime import timedelta
    from .config import parse_hhmm
    sleep = sleep or _time.sleep
    now = now or datetime.now(ET)
    f = DATA / "state" / "tick_session.json"
    sess = json.loads(f.read_text()) if f.exists() else {}
    if not sess or datetime.fromisoformat(sess["end"]) < now:
        sess = {"start": now.isoformat(), "end": (now + timedelta(minutes=session_minutes)).isoformat()}
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(sess) + "\n")
    end = datetime.fromisoformat(sess["end"])
    nxt = now.replace(second=0, microsecond=0) + timedelta(minutes=5 - now.minute % 5)
    if (now - now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)).total_seconds() < 20:
        nxt = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)  # we're at a mark
    en, close = cfg["entry"], parse_hhmm(cfg["exits"]["closeout_time"])
    if nxt > end or nxt.time() >= close or nxt.weekday() >= 5:
        return {"slot": "done", "time": now.strftime("%H:%M"), "session_end": end.strftime("%H:%M")}
    wait = max((nxt - now).total_seconds(), 0)
    sleep(wait)
    t = nxt.time()
    scan = nxt.minute % 10 == 0 and parse_hhmm(en["window_start"]) <= t < parse_hhmm(en["window_end"])
    return {"slot": "scan" if scan else "monitor", "time": nxt.strftime("%H:%M"), "waited_s": round(wait),
            "session_end": end.strftime("%H:%M")}


def news_check(api: Alpaca) -> dict:
    """Fresh headlines for held bot positions, with red-flag tags, since the last check."""
    from datetime import timedelta, timezone
    held = sorted(set(journal.open_trades()) & {p["symbol"] for p in api.positions()})
    f = DATA / "state" / "news_check.json"
    last = json.loads(f.read_text()).get("ts") if f.exists() else None
    now = datetime.now(timezone.utc)
    start = datetime.fromisoformat(last) if last else now - timedelta(hours=12)
    items = []
    if held:
        for n in api.news(held, start=start, limit=50):
            buys, negs = catalysts.tag(f"{n.get('headline', '')}. {n.get('summary', '')}")
            items.append({"time": n["created_at"], "symbols": [s for s in n.get("symbols", []) if s in held],
                          "headline": n.get("headline", ""), "red_flag_tags": negs})
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"ts": now.isoformat()}) + "\n")
    return {"held": held, "since": start.isoformat(), "flagged": [i for i in items if i["red_flag_tags"]],
            "other_headlines": [i for i in items if not i["red_flag_tags"]][:10]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="account, positions, regime and whether new trades are allowed")
    sub.add_parser("screen", help="code screen of the universe -> runs/<date>/candidates.json")
    p = sub.add_parser("data", help="indicator summary for symbols")
    p.add_argument("symbols", nargs="+")
    p = sub.add_parser("news", help="recent headlines for a symbol")
    p.add_argument("symbol")
    p.add_argument("--days", type=float, default=3)
    p = sub.add_parser("catalysts", help="tagged big-money and news catalysts from the market news feed")
    p.add_argument("--hours", type=float, default=18)
    p.add_argument("--symbols", nargs="*")
    sub.add_parser("closeout", help="3:45 PM close-out").add_argument("--dry-run", action="store_true")
    p = sub.add_parser("exit", help="sell one bot position at market (news exits); logs the reason")
    p.add_argument("symbol")
    p.add_argument("--reason", required=True)
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("propose", help="risk-check ideas.json -> proposals/<date>.json and .md")
    p.add_argument("ideas")
    for name in ("execute", "monitor"):
        p = sub.add_parser(name)
        p.add_argument("--dry-run", action="store_true")
        if name == "monitor":
            p.add_argument("--if-active", action="store_true",
                           help="do nothing unless a position or open bot order exists")
    sub.add_parser("stats", help="closed-trade statistics")
    p = sub.add_parser("tick", help="wait for the next 5-minute mark and say whether to scan, monitor or stop")
    p.add_argument("--session-minutes", type=int, default=57)
    sub.add_parser("news-check", help="new headlines with red flags for held symbols since the last check")
    sub.add_parser("report", help="end-of-day report -> reports/<date>.md")
    p = sub.add_parser("grade", help="after-the-fact grades of trades, ideas and screen candidates -> reviews/grades-<date>")
    p.add_argument("--date", help="YYYY-MM-DD (default today, US Eastern)")
    p.add_argument("--rollup", type=int, nargs="?", const=0, default=None,
                   help="totals across graded days instead (optionally only the last N)")
    p = sub.add_parser("lessons", help="print the lessons file the agents read every run")
    p.add_argument("--path", action="store_true", help="print only the file's path")
    p = sub.add_parser("reviewed", help="record symbols the agents just reviewed (skipped for the rest of the day)")
    p.add_argument("symbols", nargs="+")
    a = ap.parse_args(argv)

    cfg = config.load()
    today_d = datetime.now(ET).date()
    if a.cmd == "stats":
        out(monitor.stats())
        return 0
    if a.cmd == "tick":
        out(tick(cfg, a.session_minutes))
        return 0
    if a.cmd == "lessons":
        f = lessons.ensure()
        sys.stdout.write(str(f) + "\n" if a.path else f.read_text())
        return 0
    if a.cmd == "grade" and a.rollup is not None:
        out(grade.rollup(a.rollup or None))
        return 0
    if a.cmd == "reviewed":
        reviewed.mark(a.symbols, today_d)
        journal.log("scan_reviewed", symbols=[x.upper() for x in a.symbols])
        out({"marked": [x.upper() for x in a.symbols]})
        return 0
    dc = cfg["data"]
    api = Alpaca(cfg["mode"], dc["feed"], intraday_feed=dc.get("intraday_feed", "sip"),
                 intraday_delay_minutes=int(dc.get("intraday_delay_minutes", 16)), live_feed=dc.get("live_feed", "iex"))
    today = datetime.now(ET).date().isoformat()

    if a.cmd == "status":
        reg = regime(cfg, api)
        st = build(cfg, api, reg)
        gates = portfolio_gates(cfg, st)
        out({"mode": cfg["mode"], "equity": st.equity, "cash": st.cash,
             "positions": [p.__dict__ for p in st.positions], "drawdown_pct": round(drawdown_pct(st), 2),
             "trades_today": st.trades_today, "today_pct": round(-daily_loss_pct(st), 2),
             "day_open_equity": st.equity_day_open, "regime": reg, "max_positions_today": max_positions(cfg, st),
             "new_trades_allowed": not gates, "blocked_because": gates})
    elif a.cmd == "screen":
        reg = regime(cfg, api)
        st = build(cfg, api, reg)
        gates = portfolio_gates(cfg, st)
        skip = reviewed.today_info(today_d)
        res = screen.run(cfg, api, st.equity, {p.symbol for p in st.positions}, skip)
        journal.log("scan", passed=res["counts"]["passed"], new_candidates=len(res["candidates"]),
                    allowed=not gates)
        res.update(date=today, regime=reg, new_trades_allowed=not gates, blocked_because=gates,
                   open_slots=max(max_positions(cfg, st) - len(st.positions), 0))
        d = DATA / "runs" / today
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"candidates-{res['time'].replace(':', '')}.json"
        f.write_text(json.dumps(res, indent=2) + "\n")
        (d / "candidates.json").write_text(json.dumps(res, indent=2) + "\n")  # latest scan
        out({k: v for k, v in res.items() if k != "candidates"} |
            {"candidates": [c["symbol"] for c in res["candidates"]], "file": str(f)})
    elif a.cmd == "data":
        out(symbol_data(cfg, api, [x.upper() for x in a.symbols]))
    elif a.cmd == "news":
        out([{"time": n["created_at"], "headline": n["headline"], "summary": n.get("summary", ""),
              "source": n.get("source"), "url": n.get("url")} for n in api.news([a.symbol.upper()], days=a.days)])
    elif a.cmd == "catalysts":
        res = catalysts.scan(api, a.hours, [s.upper() for s in a.symbols] if a.symbols else None)
        d = DATA / "runs" / today
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"catalysts-{datetime.now(ET):%H%M}.json"
        f.write_text(json.dumps(res, indent=2) + "\n")
        out({"count": len(res), "file": str(f), "scores_file": str(catalysts.scores_path(today)),
             "top": [{k: e[k] for k in ("symbol", "buy_tags", "red_flag_tags", "run_since_news_pct", "code_score")}
                     for e in res[:15]]})
    elif a.cmd == "news-check":
        out(news_check(api))
    elif a.cmd == "closeout":
        out(monitor.closeout(cfg, api, a.dry_run))
    elif a.cmd == "exit":
        sym = a.symbol.upper()
        if sym not in journal.open_trades():
            out({"error": f"{sym} is not an open bot trade; refusing"})
            return 1
        if not a.dry_run:
            api.flatten(sym)
            journal.log("manual_exit", symbol=sym, reason=a.reason)
        out({"exited": sym, "reason": a.reason, "dry_run": a.dry_run})
    elif a.cmd == "propose":
        reg = regime(cfg, api)
        st = build(cfg, api, reg)
        uni = universe(cfg)
        for sym in catalysts.watchlist(today, cfg["entry"].get("max_catalyst_adds", 3)):
            uni.setdefault(sym, {"sector": "Unknown", "asset_type": "stock"})
        run_date, ideas, extra = proposals.load_ideas(a.ideas, uni)
        proposals.enrich(api, ideas, extra)
        p = proposals.build(cfg, st, run_date, ideas, extra, reg)
        j, m = proposals.write(p)
        out({"approved": [t["decision"]["symbol"] for t in p["trades"] if t["decision"]["approved"]],
             "rejected": {t["decision"]["symbol"]: t["decision"]["reasons"] for t in p["trades"]
                          if not t["decision"]["approved"]},
             "id": p["id"], "expires_at": p["expires_at"], "json": str(j), "markdown": str(m)})
    elif a.cmd == "execute":
        out(executor.run(cfg, api, a.dry_run))
    elif a.cmd == "monitor":
        if a.if_active:
            act = monitor.active(api)
            if not act["active"]:
                out(act | {"skipped": "nothing held and no open bot orders"})
                return 0
        out(monitor.run(cfg, api, a.dry_run))
    elif a.cmd == "grade":
        g = grade.grade_day(cfg, api, a.date or today)
        j, m = grade.write(g)
        out({"summary": g["summary"], "json": str(j), "markdown": str(m)})
    elif a.cmd == "report":
        sys.stdout.write(report.build(cfg, api))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
