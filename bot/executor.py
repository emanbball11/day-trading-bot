"""Place approved trades. Runs on the main branch, so only merged proposals exist here."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import journal
from .alpaca import Alpaca
from .proposals import PROPOSALS, REPO_PROPOSALS
from .risk import Idea, evaluate
from .state import CLIENT_PREFIX, build, regime

ET = ZoneInfo("America/New_York")
MAX_AGE_DAYS = 3


def pending_proposals(today: date, folder=None) -> list[dict]:
    done = {(r.get("proposal_date"), r.get("symbol")) for r in journal.read()
            if r["event"] in ("submitted", "skipped")}
    out = []
    for f in sorted((folder or PROPOSALS).glob("*.json")):
        p = json.loads(f.read_text())
        pdate = date.fromisoformat(p["date"])
        if not (0 <= (today - pdate).days <= MAX_AGE_DAYS):
            continue
        for t in p["trades"]:
            if t["decision"]["approved"] and (p["date"], t["idea"]["symbol"]) not in done:
                out.append({"proposal_date": p["date"], **t})
    return out


def run(cfg: dict, api: Alpaca, dry_run: bool = False) -> dict:
    today = datetime.now(ET).date()
    report = {"date": str(today), "dry_run": dry_run, "placed": [], "skipped": []}
    if cfg["mode"] == "halt" or journal.halted():
        report["skipped"].append({"reason": "bot is halted"})
        return report
    # Autonomous: act on the bot's own proposals. Approval: only on proposals merged into main.
    todo = pending_proposals(today, REPO_PROPOSALS if cfg["require_approval"] else PROPOSALS)
    if not todo:
        return report
    reg = regime(cfg, api)
    for t in todo:
        st = build(cfg, api, reg)  # fresh every time: earlier orders in this run change the limits
        i = t["idea"]
        idea = Idea(**{k: i[k] for k in Idea.__dataclass_fields__ if k in i})
        sym = idea.symbol

        def skip(reason):
            report["skipped"].append({"symbol": sym, "reason": reason})
            if not dry_run:
                journal.log("skipped", symbol=sym, proposal_date=t["proposal_date"], reason=reason)

        price = api.latest_trade(sym)
        if price > idea.entry * (1 + cfg["entry"]["max_chase_pct"] / 100):
            skip(f"price {price} ran more than {cfg['entry']['max_chase_pct']}% above limit {idea.entry}")
            continue
        if price <= idea.stop:
            skip(f"price {price} is already at or below the stop {idea.stop}")
            continue
        d = evaluate(cfg, st, idea, today)
        if not d.approved:
            skip("risk re-check failed: " + "; ".join(d.reasons))
            continue
        base = f"{CLIENT_PREFIX}{t['proposal_date']}-{sym}"
        placed = []
        for n, leg in zip("ab", d.legs):
            if dry_run:
                placed.append({"leg": n, "qty": leg.qty, "tp": leg.take_profit, "id": "dry-run"})
                continue
            o = api.submit_bracket(sym, leg.qty, d.entry, leg.take_profit, d.stop, f"{base}-{n}")
            placed.append({"leg": n, "qty": leg.qty, "tp": leg.take_profit, "id": o["id"],
                           "client_order_id": o["client_order_id"]})
        rec = {"symbol": sym, "proposal_date": t["proposal_date"], "entry": d.entry, "stop": d.stop,
               "qty": d.qty, "risk_per_share": d.risk_per_share, "risk_dollars": d.risk_dollars,
               "legs": placed, "sector": idea.sector, "thesis": idea.thesis, "notes": d.notes}
        report["placed"].append(rec)
        if not dry_run:
            journal.log("submitted", **rec)
    return report
