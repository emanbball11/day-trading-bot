"""Append-only trade journal (journal/trades.jsonl) plus small state files."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .paths import DATA

JOURNAL = DATA / "journal" / "trades.jsonl"
HALT = DATA / "state" / "halt.json"
STATUS = DATA / "state" / "status.json"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(event: str, **data) -> dict:
    rec = {"ts": now_iso(), "event": event, **data}
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    with open(JOURNAL, "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    return rec


def read() -> list[dict]:
    if not JOURNAL.exists():
        return []
    return [json.loads(line) for line in JOURNAL.read_text().splitlines() if line.strip()]


def open_trades() -> dict[str, dict]:
    """Latest submitted trade per symbol that has no exit/expiry recorded after it."""
    trades: dict[str, dict] = {}
    for rec in read():
        sym = rec.get("symbol")
        if rec["event"] == "submitted":
            trades[sym] = dict(rec)
        elif rec["event"] in ("exited", "entry_expired") and sym in trades:
            trades.pop(sym)
        elif rec["event"] == "filled" and sym in trades:
            trades[sym]["filled"] = True
            trades[sym]["fill_price"] = rec.get("fill_price")
            trades[sym]["fill_date"] = rec.get("fill_date")
            trades[sym]["fill_time"] = rec.get("fill_time")
        elif rec["event"] == "stop_moved" and sym in trades:
            trades[sym]["current_stop"] = rec.get("new_stop")
    return trades


def halted() -> str | None:
    if HALT.exists():
        return json.loads(HALT.read_text()).get("reason", "halted")
    return None


def set_halt(reason: str) -> None:
    HALT.parent.mkdir(parents=True, exist_ok=True)
    HALT.write_text(json.dumps({"ts": now_iso(), "reason": reason}, indent=2) + "\n")


def write_status(data: dict) -> None:
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    STATUS.write_text(json.dumps({"ts": now_iso(), **data}, indent=2, default=str) + "\n")
