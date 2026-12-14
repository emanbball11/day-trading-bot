"""Turn the agents' ideas into risk-checked proposals. Each scan writes its own file."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

from .config import ROOT
from .paths import DATA
from .risk import AccountState, Decision, Idea, clock_of, daily_loss_pct, drawdown_pct, evaluate_batch, portfolio_gates

ET = ZoneInfo("America/New_York")

PROPOSALS = DATA / "proposals"      # every proposal, both modes
REPO_PROPOSALS = ROOT / "proposals"  # approval mode: only merged PRs land here on main


def load_ideas(path: str | Path, sectors: dict[str, dict]) -> tuple[str, list[Idea], dict]:
    raw = json.loads(Path(path).read_text())
    ideas, extra = [], {}
    for i in raw["ideas"]:
        sym = i["symbol"].upper()
        ideas.append(Idea(
            symbol=sym, sector=sectors.get(sym, {}).get("sector", "Unknown"),
            entry=float(i["entry"]), stop=float(i["stop"]),
            target=float(i["target"]) if i.get("target") else None,
            conviction=int(i["conviction"]), skeptic_veto=bool(i.get("skeptic_veto", False)),
            next_earnings=i.get("next_earnings"), thesis=i.get("thesis", ""),
            asset_type=sectors.get(sym, {}).get("asset_type", "stock"),
            style=str(i.get("style", "intraday")).lower(),
            catalyst=i.get("catalyst") or None,
        ))
        extra[sym] = {k: i.get(k, "") for k in ("chart_notes", "news_notes", "catalyst_notes", "skeptic_notes",
                                                "catalyst_news_time")}
    return raw["date"], ideas, extra


def enrich(api, ideas: list[Idea], extra: dict) -> None:
    """Fill in the numbers code measures itself (never taken from an agent): live spread, and the
    move since a catalyst headline."""
    from .catalysts import run_since
    from .state import fractionable
    frac = fractionable(api)
    for i in ideas:
        i.fractionable = i.symbol in frac
        try:
            i.spread_pct = api.typical_spread_pct(i.symbol)
        except Exception:  # noqa: BLE001  unknown spread is rejected by the risk check
            i.spread_pct = None
        nt = extra.get(i.symbol, {}).get("catalyst_news_time")
        if i.catalyst and nt:
            try:
                i.catalyst_run_pct = run_since(api, i.symbol, nt)
            except Exception:  # noqa: BLE001
                i.catalyst_run_pct = None


def build(cfg: dict, st: AccountState, run_date: str, ideas: list[Idea], extra: dict, regime: dict,
          created_at: datetime | None = None) -> dict:
    created_at = created_at or datetime.now(ET)
    snapshot = {"equity": st.equity, "cash": st.cash, "positions": [p.symbol for p in st.positions],
                "drawdown_pct": round(drawdown_pct(st), 2), "trades_today": st.trades_today,
                "daily_loss_pct": round(daily_loss_pct(st), 2),
                "regime": regime, "gates": portfolio_gates(cfg, st)}
    decisions = evaluate_batch(cfg, st, ideas, created_at.date(), clock_of(created_at))
    by_sym = {i.symbol: i for i in ideas}
    trades = []
    for d in decisions:
        trades.append({"idea": asdict(by_sym[d.symbol]), "decision": asdict(d), "notes": extra.get(d.symbol, {})})
    return {"id": created_at.strftime("%Y%m%d-%H%M"), "date": run_date, "created_at": created_at.isoformat(),
            "expires_at": (created_at + timedelta(minutes=cfg["entry"]["proposal_ttl_minutes"])).isoformat(),
            "mode": cfg["mode"], "require_approval": cfg["require_approval"], "account": snapshot, "trades": trades}


def to_markdown(p: dict) -> str:
    a = p["account"]
    lines = [f"# Trade proposals {p['id']} ({p['mode']} mode), good until {p['expires_at'][11:16]} ET", "",
             f"Account equity ${a['equity']:,.2f}, cash ${a['cash']:,.2f}, drawdown {a['drawdown_pct']}%, "
             f"today {-a['daily_loss_pct']:+.2f}%, trades today {a['trades_today']}, "
             f"market regime {'bullish' if a['regime']['bull'] else 'bearish'} "
             f"(SPY {a['regime']['close']} vs 200-day {a['regime']['sma']}).", ""]
    approved = [t for t in p["trades"] if t["decision"]["approved"]]
    rejected = [t for t in p["trades"] if not t["decision"]["approved"]]
    if approved:
        if not p.get("require_approval", True):
            lines += ["Autonomous mode: the bot places these trades itself within the risk limits.", ""]
        else:
            lines += ["**Merging this pull request approves every trade below.** To skip one, delete its entry "
                      "from the JSON file in this PR before merging, or close the PR to skip them all. "
                      "Proposals expire after 10 minutes.", ""]
        lines += ["| Symbol | Style | Shares | Limit entry | Stop | Targets | Cost | Max loss | Conviction |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for t in approved:
            d, i = t["decision"], t["idea"]
            tps = " / ".join(f"{leg['qty']:g} @ {leg['take_profit']}" for leg in d["legs"])
            if d.get("fractional"):
                tps += " (fractional; target checked every 5 min)"
            lines.append(f"| {d['symbol']} | {d['style']} | {d['qty']:g} | {d['entry']} | {d['stop']} | {tps} | ${d['cost']:,.2f} "
                         f"| ${d['risk_dollars']:,.2f} | {i['conviction']}/10 |")
        lines.append("")
        for t in approved:
            d, i, n = t["decision"], t["idea"], t["notes"]
            lines += [f"## {d['symbol']} ({i['sector']})", "", f"**Thesis:** {i['thesis']}", "",
                      f"**Chart:** {n.get('chart_notes', '')}", "", f"**News:** {n.get('news_notes', '')}", "",
                      f"**Catalyst:** {n.get('catalyst_notes', '') or 'none'}"
                      + (f" (up {i['catalyst_run_pct']}% since the headline)" if i.get("catalyst_run_pct") is not None else ""), "",
                      f"**Skeptic:** {n.get('skeptic_notes', '')}", "",
                      (f"Next earnings: {i['next_earnings']}. " if i.get("asset_type") != "etf" else "ETF. ")
                      + (f"Spread {i['spread_pct']:.2f}%. " if i.get("spread_pct") is not None else "")
                      + " ".join(d["notes"]), ""]
    else:
        lines += ["No trades passed every check today.", ""]
    if rejected:
        lines += ["## Rejected by the risk manager", ""]
        for t in rejected:
            lines.append(f"- **{t['decision']['symbol']}**: " + "; ".join(t["decision"]["reasons"]))
        lines.append("")
    lines += ["_Generated by the day trading bot. Not financial advice; paper mode until Ethan says otherwise._"]
    return "\n".join(lines) + "\n"


def write(p: dict) -> tuple[Path, Path]:
    PROPOSALS.mkdir(parents=True, exist_ok=True)
    j, m = PROPOSALS / f"{p['id']}.json", PROPOSALS / f"{p['id']}.md"
    j.write_text(json.dumps(p, indent=2, default=str) + "\n")
    m.write_text(to_markdown(p))
    return j, m
