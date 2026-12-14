"""Remember which symbols the agents reviewed today so the 10-minute scans don't redo the work.

A reviewed name is skipped for the rest of the day unless it earns a second look (Ethan, 2026-12-14):
at least `entry.review_again_after_minutes` have passed since the review AND the stock has since made a
new high of the day (price above the higher of the day high and the price at review) or reclaimed VWAP
after being below it at review. Each entry keeps the scan numbers seen at review time for that check.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .paths import DATA

ET = ZoneInfo("America/New_York")
PATH = DATA / "state" / "reviewed.json"


def load() -> dict[str, dict]:
    raw = json.loads(PATH.read_text()) if PATH.exists() else {}
    # old format: {"SYM": "YYYY-MM-DD"}
    return {k: (v if isinstance(v, dict) else {"date": v}) for k, v in raw.items()}


def _latest_candidates(today: date) -> dict[str, dict]:
    f = DATA / "runs" / today.isoformat() / "candidates.json"
    try:
        return {c["symbol"]: c for c in json.loads(f.read_text()).get("candidates", [])}
    except (OSError, json.JSONDecodeError, KeyError):
        return {}


def mark(symbols: list[str], today: date, now: datetime | None = None) -> None:
    now = now or datetime.now(ET)
    data = load()
    cands = _latest_candidates(today)
    for s in symbols:
        s = s.upper()
        c = cands.get(s, {})
        prev = data.get(s, {})
        data[s] = {"date": today.isoformat(), "time": now.strftime("%H:%M"),
                   "price": c.get("price"), "day_high": c.get("day_high"), "vwap": c.get("vwap"),
                   "times_reviewed": (prev.get("times_reviewed", 0) if prev.get("date") == today.isoformat() else 0) + 1}
    cutoff = (today - timedelta(days=30)).isoformat()
    data = {k: v for k, v in data.items() if v["date"] >= cutoff}
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(dict(sorted(data.items())), indent=2) + "\n")


def recent(cooldown_days: int, today: date) -> set[str]:
    cutoff = (today - timedelta(days=cooldown_days)).isoformat()
    return {k for k, v in load().items() if v["date"] >= cutoff}


def today_set(today: date) -> set[str]:
    """Symbols reviewed today."""
    return recent(0, today)


def today_info(today: date) -> dict[str, dict]:
    return {k: v for k, v in load().items() if v["date"] == today.isoformat()}


def waited_enough(info: dict, now: datetime, minutes: int) -> bool:
    t = info.get("time")
    if not t:
        return False  # old-format entry: no review time, keep skipping
    rev = now.replace(hour=int(t[:2]), minute=int(t[3:5]), second=0, microsecond=0)
    return now - rev >= timedelta(minutes=minutes)


def comeback_reason(info: dict, price: float, vwap: float | None) -> str | None:
    """Why a reviewed name deserves a second look, or None. price is live; vwap is from today's bars."""
    seen = [x for x in (info.get("day_high"), info.get("price")) if x is not None]
    if seen and price > max(seen):
        return f"new high of day {price} above {max(seen)} at the {info.get('time')} review"
    was_below = info.get("price") is not None and info.get("vwap") is not None and info["price"] <= info["vwap"]
    if was_below and vwap is not None and price > vwap:
        return f"reclaimed VWAP {vwap} after being below it at the {info.get('time')} review"
    return None
