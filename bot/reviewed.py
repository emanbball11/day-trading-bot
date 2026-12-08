"""Remember which symbols the agents reviewed today so the 10-minute scans don't redo the work."""
from __future__ import annotations

import json
from datetime import date, timedelta

from .paths import DATA

PATH = DATA / "state" / "reviewed.json"


def load() -> dict[str, str]:
    return json.loads(PATH.read_text()) if PATH.exists() else {}


def mark(symbols: list[str], today: date) -> None:
    data = load()
    for s in symbols:
        data[s.upper()] = today.isoformat()
    cutoff = (today - timedelta(days=30)).isoformat()
    data = {k: v for k, v in data.items() if v >= cutoff}
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(dict(sorted(data.items())), indent=2) + "\n")


def recent(cooldown_days: int, today: date) -> set[str]:
    cutoff = (today - timedelta(days=cooldown_days)).isoformat()
    return {k for k, v in load().items() if v >= cutoff}


def today_set(today: date) -> set[str]:
    """Symbols reviewed today: skipped for the rest of the trading day."""
    return recent(0, today)
