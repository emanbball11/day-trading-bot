"""After-the-fact grading: what really happened to every trade, idea and screened candidate.

This is how the bot learns. For one trading day it replays 5-minute bars after each decision:
- closed trades: the R it made, and how far price ran after the exit (did we sell too early?)
- ideas (approved or rejected by the risk manager): would the limit entry have filled, and did the
  stop or the target come first?
- code-screen candidates (first appearance only): buying at the scan price with the screen's own
  suggested intraday stop and first target, what would have happened?

Grades are written to reviews/grades-<date>.json and .md. They never change config or rules; the
end-of-day and weekly reviews read them and write lessons (lessons.md) or propose changes to Ethan.
The replay is approximate: 5-minute bars, and when one bar touches both stop and target the stop is
assumed to come first.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import parse_hhmm
from .paths import DATA

ET = ZoneInfo("America/New_York")
UTC = timezone.utc
REVIEWS = DATA / "reviews"
RTH_OPEN, RTH_CLOSE = time(9, 30), time(16, 0)


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _et(d: str, hhmm: str) -> datetime:
    h, m = int(hhmm[:2]), int(hhmm[-2:])
    return datetime.combine(date.fromisoformat(d), time(h, m), ET)


def _rth(bars: list[dict]) -> list[dict]:
    out = []
    for b in bars:
        t = _ts(b["t"]).astimezone(ET)
        if RTH_OPEN <= t.time() < RTH_CLOSE:
            out.append({**b, "_t": t})
    return out


def replay(bars: list[dict], start: datetime, entry: float | None, stop: float, target: float | None,
           end: datetime, fill_minutes: int | None = 10) -> dict:
    """Replay a long trade on 5-minute bars (oldest first).

    entry=None means buy at the open of the first bar at or after start (a market-style entry).
    Otherwise a limit buy that fills if a bar starting within fill_minutes trades at or below it
    (fill_minutes=None: any time before end).
    """
    bars = [b for b in _rth(bars) if start <= b["_t"] < end]
    if not bars:
        return {"outcome": "no_data"}
    fill_i = fill_px = None
    for i, b in enumerate(bars):
        if entry is None:
            fill_i, fill_px = i, float(b["o"])
            break
        if fill_minutes is not None and b["_t"] >= start + timedelta(minutes=fill_minutes):
            break
        if float(b["l"]) <= entry:
            fill_i, fill_px = i, min(entry, float(b["o"]))
            break
    if fill_i is None:
        last = float(bars[-1]["c"])
        return {"outcome": "no_fill", "high_after": max(float(b["h"]) for b in bars),
                "close_at_end": last, "end_vs_entry_pct": round(100 * (last / entry - 1), 2) if entry else None}
    risk = fill_px - stop
    if risk <= 0:
        return {"outcome": "bad_plan", "fill": fill_px, "note": "stop at or above the fill price"}
    hi, lo = fill_px, fill_px
    outcome, exit_px, exit_t = None, None, None
    for b in bars[fill_i:]:
        h, l = float(b["h"]), float(b["l"])
        if l <= stop:  # conservative: stop first when one bar touches both
            outcome, exit_px, exit_t = "stop", min(stop, float(b["o"])), b["_t"]
            lo = min(lo, l)
            break
        hi, lo = max(hi, h), min(lo, l)
        if target and h >= target:
            outcome, exit_px, exit_t = "target", max(target, float(b["o"])), b["_t"]
            break
    if outcome is None:
        outcome, exit_px, exit_t = "time_exit", float(bars[-1]["c"]), bars[-1]["_t"]
    r = lambda px: round((px - fill_px) / risk, 2)  # noqa: E731
    return {"outcome": outcome, "fill": round(fill_px, 4), "fill_time": bars[fill_i]["_t"].strftime("%Y-%m-%d %H:%M"),
            "exit": round(exit_px, 4), "exit_time": exit_t.strftime("%Y-%m-%d %H:%M"), "r": r(exit_px),
            "max_r": r(hi), "min_r": r(lo), "pct": round(100 * (exit_px / fill_px - 1), 2),
            "close_at_end": float(bars[-1]["c"]), "close_r": r(float(bars[-1]["c"]))}


def _end(cfg: dict, d: str, style: str, start: datetime) -> datetime:
    if style == "swing":
        return start + timedelta(hours=cfg["exits"]["swing"]["max_hold_hours"])
    co = parse_hhmm(cfg["exits"]["closeout_time"])
    return datetime.combine(date.fromisoformat(d), co, ET)


def _bars(api, symbols: list[str], start: datetime, end: datetime) -> dict[str, list[dict]]:
    if not symbols:
        return {}
    now = datetime.now(UTC) - timedelta(minutes=16)  # free plan: recent SIP bars are refused
    end = min(end.astimezone(UTC), now)
    return api.bars(sorted(set(symbols)), "5Min", start.astimezone(UTC) - timedelta(minutes=5), end, feed="sip")


def load_proposals(d: str) -> list[dict]:
    out = []
    for f in sorted((DATA / "proposals").glob(f"{d.replace('-', '')}-*.json")):
        try:
            out.append(json.loads(f.read_text()))
        except (OSError, json.JSONDecodeError):
            continue
    return out


def load_candidates(d: str) -> list[dict]:
    """First appearance of each candidate that day (plus any second look), with the scan time."""
    seen, out = set(), []
    for f in sorted((DATA / "runs" / d).glob("candidates-*.json")):
        try:
            res = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        for c in res.get("candidates", []):
            if c["symbol"] in seen and not c.get("second_look"):
                continue  # repeats of the same scan result; a second look is graded on its own
            seen.add(c["symbol"])
            out.append({**c, "_scan_time": res.get("time") or f.stem.split("-")[-1]})
    return out


def grade_day(cfg: dict, api, d: str) -> dict:
    proposals = load_proposals(d)
    cands = load_candidates(d)
    recs = [r for r in _journal() if _et_day(r["ts"]) == d]
    day_open, day_end = _et(d, "0930"), _end(cfg, d, "intraday", _et(d, "0930"))
    swing_end = day_open + timedelta(hours=cfg["exits"]["swing"]["max_hold_hours"] + 24)

    syms = {c["symbol"] for c in cands} | {r["symbol"] for r in recs if r.get("symbol")}
    syms |= {t["idea"]["symbol"] for p in proposals for t in p.get("trades", [])}
    bars = _bars(api, sorted(syms), day_open, swing_end) if syms else {}
    ttl = int(cfg["entry"].get("entry_order_ttl_minutes", 10))

    ideas = []
    for p in proposals:
        created = _ts(p["created_at"]).astimezone(ET)
        for t in p.get("trades", []):
            i, dec = t["idea"], t["decision"]
            style = i.get("style", "intraday")
            g = replay(bars.get(i["symbol"], []), created, float(i["entry"]), float(i["stop"]),
                       i.get("target"), _end(cfg, d, style, created), ttl)
            later = None
            if g["outcome"] == "no_fill":  # would it have worked with patience?
                later = replay(bars.get(i["symbol"], []), created, float(i["entry"]), float(i["stop"]),
                               i.get("target"), _end(cfg, d, style, created), None)
            ideas.append({"symbol": i["symbol"], "time": created.strftime("%H:%M"), "style": style,
                          "entry": i["entry"], "stop": i["stop"], "target": i.get("target"),
                          "conviction": i.get("conviction"), "catalyst": i.get("catalyst"),
                          "approved": dec.get("approved"), "reasons": dec.get("reasons", []),
                          "skeptic_notes": t.get("notes", {}).get("skeptic_notes", ""),
                          "result": g, "result_if_left_open": later,
                          "verdict": _idea_verdict(dec.get("approved"), g, later)})

    idea_syms = {x["symbol"] for x in ideas}
    reviewed = set()
    for r in recs:
        if r["event"] == "scan_reviewed":
            reviewed |= set(r.get("symbols", []))
    candidates = []
    for c in cands:
        start = _et(d, c["_scan_time"].replace(":", ""))
        sug = (c.get("suggested") or {}).get("intraday") or {}
        stop, target = sug.get("stop"), sug.get("first_target")
        if not stop:
            continue
        g = replay(bars.get(c["symbol"], []), start, None, float(stop), target, day_end)
        candidates.append({"symbol": c["symbol"], "scan_time": c["_scan_time"], "asset_type": c.get("asset_type"),
                           "sector": c.get("sector"), "price": c.get("price"), "gain_today_pct": c.get("gain_today_pct"),
                           "relative_volume": c.get("relative_volume"), "rsi5": c.get("rsi5"),
                           "pct_above_vwap": c.get("pct_above_vwap"), "catalyst": c.get("catalyst"),
                           "became_idea": c["symbol"] in idea_syms, "second_look": c.get("second_look"), "reviewed": c["symbol"] in reviewed,
                           "stop": stop, "target": target, "result": g})

    trades = []
    subs = {}
    for r in _journal():
        if r["event"] == "submitted":
            subs[r["symbol"]] = r
        if r["event"] == "exited" and _et_day(r["ts"]) == d:
            s = subs.get(r["symbol"], {})
            exit_t = _ts(r["ts"]).astimezone(ET)
            after = [b for b in _rth(bars.get(r["symbol"], [])) if exit_t <= b["_t"] < day_end + timedelta(minutes=15)]
            rps = s.get("risk_per_share")
            ran = None
            if after and rps:
                ran = round((max(float(b["h"]) for b in after) - r["exit_price"]) / rps, 2)
            trades.append({"symbol": r["symbol"], "style": r.get("style"), "r": r.get("r_multiple"),
                           "pnl": r.get("pnl"), "hours_held": r.get("hours_held"), "exit_price": r.get("exit_price"),
                           "catalyst": s.get("catalyst"), "thesis": s.get("thesis"),
                           "ran_after_exit_r": ran, "verdict": _trade_verdict(r.get("r_multiple"), ran)})

    res = {"date": d, "graded_at": datetime.now(UTC).isoformat(timespec="seconds"),
           "method": "5-minute SIP bars; stop assumed first when a bar hits both; intraday ends at close-out",
           "trades": trades, "ideas": ideas, "candidates": candidates, "summary": _summary(trades, ideas, candidates)}
    return res


def _idea_verdict(approved, g, later) -> str:
    o = g["outcome"]
    if o in ("no_data", "bad_plan"):
        return o
    if o == "no_fill":
        lo = (later or {}).get("outcome")
        tail = f"; left open it would have ended {lo} ({later.get('r')}R)" if lo not in (None, "no_fill") else ""
        return ("entry would not have filled" if not approved else "entry did not fill") + tail
    won = g["r"] > 0
    if approved:
        return f"{'good' if won else 'losing'} trade ({o}, {g['r']}R)"
    return (f"MISSED WIN: rejected but would have made {g['r']}R ({o})" if won
            else f"good rejection: would have lost {g['r']}R ({o})")


def _trade_verdict(r, ran) -> str:
    if r is None:
        return "unknown"
    s = "win" if r > 0 else "loss"
    if ran is not None and ran >= 1:
        s += f"; price ran another {ran}R after the exit (exit may have been early)"
    return s


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def _summary(trades, ideas, cands) -> dict:
    filled = [c["result"] for c in cands if "r" in c["result"]]
    rej = [i for i in ideas if not i["approved"] and "r" in i["result"]]
    return {
        "closed_trades": len(trades), "trades_avg_r": _avg([t["r"] for t in trades]),
        "ideas": len(ideas), "rejected_ideas": sum(1 for i in ideas if not i["approved"]),
        "rejected_that_would_have_won": sum(1 for i in rej if i["result"]["r"] > 0),
        "rejected_that_would_have_lost": sum(1 for i in rej if i["result"]["r"] <= 0),
        "rejected_avg_r": _avg([i["result"]["r"] for i in rej]),
        "candidates": len(cands), "candidates_target_first": sum(1 for g in filled if g["outcome"] == "target"),
        "candidates_stopped": sum(1 for g in filled if g["outcome"] == "stop"),
        "candidates_time_exit": sum(1 for g in filled if g["outcome"] == "time_exit"),
        "candidates_avg_r": _avg([g["r"] for g in filled]),
        "candidates_avg_max_r": _avg([g["max_r"] for g in filled]),
    }


def _journal() -> list[dict]:
    from . import journal
    return journal.read()


def _et_day(ts: str) -> str:
    return _ts(ts).astimezone(ET).date().isoformat()


def to_markdown(g: dict) -> str:
    s = g["summary"]
    L = [f"# Grades for {g['date']}", "",
         f"_Replayed after the fact on {g['method']}. Approximate; for learning, not accounting._", "",
         "## Summary", "",
         f"- Closed trades: {s['closed_trades']} (average {s['trades_avg_r']}R)",
         f"- Ideas: {s['ideas']}, rejected {s['rejected_ideas']}: {s['rejected_that_would_have_won']} would have won, "
         f"{s['rejected_that_would_have_lost']} would have lost (average {s['rejected_avg_r']}R)",
         f"- Screen candidates (bought at scan price, screen's stop and first target): {s['candidates']}: "
         f"{s['candidates_target_first']} hit target first, {s['candidates_stopped']} stopped, "
         f"{s['candidates_time_exit']} still open at close-out; average {s['candidates_avg_r']}R, "
         f"average best point {s['candidates_avg_max_r']}R", ""]
    L += ["## Closed trades", ""]
    L += [f"- **{t['symbol']}** {t['style']}: {t['r']}R, ${t['pnl']}. {t['verdict']}" for t in g["trades"]] or ["None."]
    L += ["", "## Ideas", ""]
    for i in g["ideas"]:
        why = "approved" if i["approved"] else "rejected: " + "; ".join(i["reasons"])
        L.append(f"- **{i['symbol']}** {i['time']} conviction {i['conviction']} ({why}). {i['verdict']}.")
    if not g["ideas"]:
        L.append("None.")
    L += ["", "## Screen candidates", "", "| Symbol | Scan | Gain at scan | Rel vol | Idea? | Outcome | R | Best R | Worst R |",
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for c in g["candidates"]:
        r = c["result"]
        L.append(f"| {c['symbol']} | {c['scan_time']} | {c['gain_today_pct']}% | {c['relative_volume']} | "
                 f"{'yes' if c['became_idea'] else 'no'} | {r['outcome']} | {r.get('r', '')} | {r.get('max_r', '')} | "
                 f"{r.get('min_r', '')} |")
    return "\n".join(L) + "\n"


def write(g: dict) -> tuple[Path, Path]:
    REVIEWS.mkdir(parents=True, exist_ok=True)
    j = REVIEWS / f"grades-{g['date']}.json"
    m = REVIEWS / f"grades-{g['date']}.md"
    j.write_text(json.dumps(g, indent=1, default=str) + "\n")
    m.write_text(to_markdown(g))
    return j, m


def rollup(days: int | None = None) -> dict:
    """Totals across every graded day (or the last N), for the weekly and monthly reviews."""
    files = sorted(REVIEWS.glob("grades-*.json"))
    if days:
        files = files[-days:]
    gs = [json.loads(f.read_text()) for f in files]
    trades = [t for g in gs for t in g["trades"]]
    ideas = [i for g in gs for i in g["ideas"]]
    cands = [c for g in gs for c in g["candidates"]]
    out = {"days": [g["date"] for g in gs], "totals": _summary(trades, ideas, cands)}
    # Which rejection reasons cost money and which saved it
    by_reason: dict[str, list[float]] = {}
    for i in ideas:
        if i["approved"] or "r" not in i["result"]:
            continue
        for reason in i["reasons"] or ["(none)"]:
            key = re.sub(r"\d+(\.\d+)?", "N", reason)  # "conviction 4 below 6" -> "conviction N below N"
            by_reason.setdefault(key, []).append(i["result"]["r"])
    out["rejections_by_reason"] = {k: {"n": len(v), "avg_r": _avg(v), "would_have_won": sum(1 for x in v if x > 0)}
                                   for k, v in by_reason.items()}
    by_conv: dict[str, list[float]] = {}
    for i in ideas:
        if "r" in i["result"]:
            by_conv.setdefault(str(i["conviction"]), []).append(i["result"]["r"])
    out["ideas_by_conviction"] = {k: {"n": len(v), "avg_r": _avg(v)} for k, v in sorted(by_conv.items())}
    picked = [c["result"]["r"] for c in cands if c["became_idea"] and "r" in c["result"]]
    passed = [c["result"]["r"] for c in cands if not c["became_idea"] and "r" in c["result"]]
    out["agents_vs_screen"] = {"became_idea": {"n": len(picked), "avg_r": _avg(picked)},
                               "passed_over": {"n": len(passed), "avg_r": _avg(passed)}}
    out["note"] = "Fewer than 30 graded trades or ideas is too few to change a rule; treat as hints."
    return out
