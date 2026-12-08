"""Command line entry point: python -m bot <command>."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config, executor, journal, monitor, proposals, report, reviewed, screen
from .alpaca import Alpaca
from .config import ROOT
from .paths import DATA
from .indicators import summarize
from .risk import drawdown_pct, max_positions, portfolio_gates
from .state import build, regime, universe

ET = ZoneInfo("America/New_York")


def out(obj) -> None:
    json.dump(obj, sys.stdout, indent=2, default=str)
    sys.stdout.write("\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="account, positions, regime and whether new trades are allowed")
    sub.add_parser("screen", help="code screen of the universe -> runs/<date>/candidates.json")
    p = sub.add_parser("data", help="indicator summary for symbols")
    p.add_argument("symbols", nargs="+")
    p = sub.add_parser("news", help="recent headlines for a symbol")
    p.add_argument("symbol")
    p = sub.add_parser("propose", help="risk-check ideas.json -> proposals/<date>.json and .md")
    p.add_argument("ideas")
    for name in ("execute", "monitor"):
        p = sub.add_parser(name)
        p.add_argument("--dry-run", action="store_true")
    sub.add_parser("stats", help="closed-trade statistics")
    sub.add_parser("report", help="end-of-day report -> reports/<date>.md")
    p = sub.add_parser("reviewed", help="record symbols the agents just reviewed")
    p.add_argument("symbols", nargs="+")
    a = ap.parse_args(argv)

    cfg = config.load()
    today_d = datetime.now(ET).date()
    if a.cmd == "stats":
        out(monitor.stats())
        return 0
    if a.cmd == "reviewed":
        reviewed.mark(a.symbols, today_d)
        journal.log("scan_reviewed", symbols=[x.upper() for x in a.symbols])
        out({"marked": [x.upper() for x in a.symbols]})
        return 0
    api = Alpaca(cfg["mode"], cfg["data"]["feed"])
    today = datetime.now(ET).date().isoformat()

    if a.cmd == "status":
        reg = regime(cfg, api)
        st = build(cfg, api, reg)
        gates = portfolio_gates(cfg, st)
        out({"mode": cfg["mode"], "equity": st.equity, "cash": st.cash,
             "positions": [p.__dict__ for p in st.positions], "drawdown_pct": round(drawdown_pct(st), 2),
             "trades_last_7d": st.trades_last_7d, "regime": reg, "max_positions_today": max_positions(cfg, st),
             "new_trades_allowed": not gates, "blocked_because": gates})
    elif a.cmd == "screen":
        reg = regime(cfg, api)
        st = build(cfg, api, reg)
        gates = portfolio_gates(cfg, st)
        skip = reviewed.recent(cfg["data"].get("review_cooldown_days", 5), today_d)
        res = screen.run(cfg, api, st.equity, {p.symbol for p in st.positions}, skip)
        journal.log("scan", passed=res["counts"]["passed"], new_candidates=len(res["candidates"]),
                    allowed=not gates)
        res.update(date=today, regime=reg, new_trades_allowed=not gates, blocked_because=gates,
                   open_slots=max(max_positions(cfg, st) - len(st.positions), 0))
        d = DATA / "runs" / today
        d.mkdir(parents=True, exist_ok=True)
        (d / "candidates.json").write_text(json.dumps(res, indent=2) + "\n")
        out({k: v for k, v in res.items() if k != "candidates"} |
            {"candidates": [c["symbol"] for c in res["candidates"]], "file": str(d / "candidates.json")})
    elif a.cmd == "data":
        bars = api.daily_bars([s.upper() for s in a.symbols], days=cfg["data"]["history_days"])
        uni = universe(cfg)
        out({s: (summarize(bars.get(s, [])) or {"error": "not enough history"}) |
             {"sector": uni.get(s, {}).get("sector", "Unknown"), "asset_type": uni.get(s, {}).get("asset_type", "stock")} for s in (x.upper() for x in a.symbols)})
    elif a.cmd == "news":
        out([{"time": n["created_at"], "headline": n["headline"], "summary": n.get("summary", ""),
              "source": n.get("source"), "url": n.get("url")} for n in api.news([a.symbol.upper()])])
    elif a.cmd == "propose":
        reg = regime(cfg, api)
        st = build(cfg, api, reg)
        run_date, ideas, extra = proposals.load_ideas(a.ideas, universe(cfg))
        p = proposals.build(cfg, st, run_date, ideas, extra, reg)
        j, m = proposals.write(p)
        out({"approved": [t["decision"]["symbol"] for t in p["trades"] if t["decision"]["approved"]],
             "rejected": {t["decision"]["symbol"]: t["decision"]["reasons"] for t in p["trades"]
                          if not t["decision"]["approved"]},
             "json": str(j), "markdown": str(m)})
    elif a.cmd == "execute":
        out(executor.run(cfg, api, a.dry_run))
    elif a.cmd == "monitor":
        out(monitor.run(cfg, api, a.dry_run))
    elif a.cmd == "report":
        sys.stdout.write(report.build(cfg, api))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
