"""Place approved trades. The only code that opens positions.

Autonomous mode acts on the bot's own proposals; approval mode only on proposals merged into
main. Either way a proposal is only good for entry.proposal_ttl_minutes, and every trade gets a
fresh risk check against the live account, price and spread right before the order.
"""
from __future__ import annotations

import json
import time as _time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import journal
from .alpaca import Alpaca
from .proposals import PROPOSALS, REPO_PROPOSALS
from .risk import Idea, clock_of, evaluate
from .state import CLIENT_PREFIX, build, fractionable, regime

ET = ZoneInfo("America/New_York")


def pending_proposals(now: datetime, folder=None) -> list[dict]:
    done = {(r.get("proposal_id"), r.get("symbol")) for r in journal.read()
            if r["event"] in ("submitted", "skipped")}
    out = []
    for f in sorted((folder or PROPOSALS).glob("*.json")):
        p = json.loads(f.read_text())
        if "expires_at" not in p:
            continue
        if not (datetime.fromisoformat(p["created_at"]) <= now <= datetime.fromisoformat(p["expires_at"])):
            continue
        for t in p["trades"]:
            if t["decision"]["approved"] and (p["id"], t["idea"]["symbol"]) not in done:
                out.append({"proposal_id": p["id"], "proposal_date": p["date"], **t})
    return out


def place_fractional(api: Alpaca, sym: str, d, base: str, dry_run: bool, wait_s: float) -> list[dict]:
    """Fractional entry: a day limit buy, then (once it fills) a day stop for the filled shares.

    Alpaca takes no bracket orders on fractional shares, so the stop goes in separately as soon as the
    buy fills. If it hasn't filled within wait_s, the monitor places the stop on its next pass.
    """
    if dry_run:
        return [{"leg": "f", "qty": d.qty, "tp": d.target, "id": "dry-run"}]
    o = api.submit_order(sym, d.qty, "buy", "limit", f"{base}-f", limit_price=d.entry)
    legs = [{"leg": "f", "qty": d.qty, "tp": d.target, "id": o["id"], "client_order_id": o["client_order_id"]}]
    deadline = _time.time() + wait_s
    while True:
        cur = api.order_by_client_id(f"{base}-f") or o
        filled = float(cur.get("filled_qty") or 0)
        if cur.get("status") == "filled" or _time.time() >= deadline:
            break
        _time.sleep(2)
    if filled > 0:
        try:
            if cur.get("status") != "filled":
                api.cancel_order(cur["id"])  # take what filled; the monitor resizes the stop if more fills
            s = api.submit_order(sym, filled, "sell", "stop", f"{base}-s", stop_price=d.stop)
            legs.append({"leg": "s", "qty": filled, "id": s["id"], "client_order_id": s["client_order_id"]})
        except Exception as e:  # noqa: BLE001  the buy is live: journal it anyway; the monitor places the stop
            legs.append({"leg": "s", "error": str(e)[:200]})
    return legs


def run(cfg: dict, api: Alpaca, dry_run: bool = False, now: datetime | None = None, wait_s: float = 60) -> dict:
    now = now or datetime.now(ET)
    today = now.date()
    report = {"time": now.isoformat(timespec="seconds"), "dry_run": dry_run, "placed": [], "skipped": []}
    if cfg["mode"] == "halt" or journal.halted():
        report["skipped"].append({"reason": "bot is halted"})
        return report
    todo = pending_proposals(now, REPO_PROPOSALS if cfg["require_approval"] else PROPOSALS)
    if not todo:
        return report
    reg = regime(cfg, api)
    frac = fractionable(api)
    for t in todo:
        st = build(cfg, api, reg)  # fresh every time: earlier orders in this run change the limits
        i = t["idea"]
        idea = Idea(**{k: i[k] for k in Idea.__dataclass_fields__ if k in i})
        sym = idea.symbol

        def skip(reason):
            report["skipped"].append({"symbol": sym, "reason": reason})
            if not dry_run:
                journal.log("skipped", symbol=sym, proposal_id=t["proposal_id"], reason=reason)

        price = api.latest_trade(sym)
        if price > idea.entry * (1 + cfg["entry"]["max_chase_pct"] / 100):
            skip(f"price {price} ran more than {cfg['entry']['max_chase_pct']}% above limit {idea.entry}")
            continue
        if price <= idea.stop:
            skip(f"price {price} is already at or below the stop {idea.stop}")
            continue
        idea.spread_pct = api.typical_spread_pct(sym)  # measured now by code, never taken from the proposal
        idea.fractionable = sym in frac
        d = evaluate(cfg, st, idea, today, clock_of(now))
        if not d.approved:
            skip("risk re-check failed: " + "; ".join(d.reasons))
            continue
        base = f"{CLIENT_PREFIX}{t['proposal_id']}-{sym}"
        placed = []
        if d.fractional:
            placed = place_fractional(api, sym, d, base, dry_run, wait_s)
        for n, leg in zip("ab", [] if d.fractional else d.legs):
            if dry_run:
                placed.append({"leg": n, "qty": leg.qty, "tp": leg.take_profit, "id": "dry-run"})
                continue
            o = api.submit_bracket(sym, leg.qty, d.entry, leg.take_profit, d.stop, f"{base}-{n}")
            placed.append({"leg": n, "qty": leg.qty, "tp": leg.take_profit, "id": o["id"],
                           "client_order_id": o["client_order_id"]})
        rec = {"symbol": sym, "proposal_id": t["proposal_id"], "style": d.style, "entry": d.entry, "stop": d.stop,
               "qty": d.qty, "risk_per_share": d.risk_per_share, "risk_dollars": d.risk_dollars,
               "legs": placed, "fractional": d.fractional, "target": d.target or None, "sector": idea.sector, "thesis": idea.thesis, "catalyst": idea.catalyst,
               "spread_pct": idea.spread_pct, "notes": d.notes}
        report["placed"].append(rec)
        if not dry_run:
            journal.log("submitted", **rec)
    return report
