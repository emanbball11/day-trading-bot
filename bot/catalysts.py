"""News and big-money catalysts from Alpaca's news feed.

The code does the cheap part: pull fresh headlines, tag the ones that look like insider buying,
13D/13G stakes or big-company deals, and measure how far each stock has moved since. The
catalyst-analyst agent reads the result, scores names 0 to 3 and may add up to
entry.max_catalyst_adds names to today's watchlist. A score is a reason to look, never a
reason to skip the other checks.

SEC EDGAR is blocked from the cloud environment, so filings arrive through the news feed.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .alpaca import Alpaca
from .paths import DATA

ET = ZoneInfo("America/New_York")

BUY_PATTERNS = {
    "insider_buy": [r"\binsider (buy|buys|buying|purchase)",
                    r"\b(director|ceo|cfo|coo|chair\w*|president|officer|insider|founder)\b.{0,80}\b(buys|bought|purchases|purchased|acquires|acquired|adds)\b.{0,60}\b(shares|stock|stake)",
                    r"form 4\b.{0,60}\b(purchase|buy)"],
    "13d": [r"\b13d\b", r"\bactivist\b"],
    "13g": [r"\b13g\b"],
    "stake": [r"\b(takes?|took|builds?|built|discloses?|disclosed|boosts?|raises?|lifts?|ups) (a |its )?(new |\d+(\.\d+)?% )?(passive )?stake\b"],
    "deal": [r"\bto acquire\b", r"\bagrees? to buy\b", r"\bacquisition of\b", r"\bstrategic investment\b", r"\binvests? \$",
             r"\bmerger agreement\b", r"\bbuyout\b", r"\btakeover\b", r"\btender offer\b"],
}
NEGATIVE_PATTERNS = {
    "offering": [r"\b(public|secondary|stock|share|equity) offering\b", r"\bpriced? .{0,30}offering\b", r"\bdilut"],
    "downgrade": [r"\bdowngrade"],
    "legal": [r"\binvestigation\b", r"\bprobe\b", r"\bsubpoena\b", r"\bclass action\b", r"\bfraud\b", r"\blawsuit\b", r"\bto block\b"],
    "guidance_cut": [r"\b(cuts?|lowers?|slashes?|withdraws?) .{0,30}(guidance|outlook|forecast)"],
    "halt": [r"\btrading halt", r"\bhalted\b"],
    "binary_event": [r"\bfda\b.{0,40}\b(decision|panel|advisory|pdufa)", r"\bpdufa\b", r"\bcourt ruling\b", r"\bverdict\b"],
    "insider_sell": [r"\b(sells|sold|selling|dumps|unloads)\b.{0,60}\b(shares|stock|stake)\b"],
    "bankruptcy": [r"\bbankrupt", r"\bchapter 11\b", r"\bgoing concern\b"],
}
BASE_SCORE = {"insider_buy": 2, "13d": 2, "13g": 1, "stake": 2, "deal": 2}


def tag(text: str) -> tuple[list[str], list[str]]:
    t = text.lower()
    buys = [k for k, pats in BUY_PATTERNS.items() if any(re.search(p, t) for p in pats)]
    negs = [k for k, pats in NEGATIVE_PATTERNS.items() if any(re.search(p, t) for p in pats)]
    if "insider_sell" in negs and "insider_buy" in buys:
        negs.remove("insider_sell")
    if "insider_buy" in buys and re.search(r"\b(restricted stock|rsus?|grant\w*|award\w*|option exercise|no cost)\b", t):
        buys.remove("insider_buy")  # compensation, not an open-market buy
    return buys, negs


def code_score(buys: list[str], negs: list[str]) -> int:
    s = max([BASE_SCORE[b] for b in buys], default=0)
    if len(buys) > 1:
        s += 1
    if negs:
        s -= 2
    return max(min(s, 3), -2)


def price_at(bars: list[dict], when: datetime) -> float | None:
    """Close of the last bar that started before `when` (any session)."""
    before = [b for b in bars if datetime.fromisoformat(b["t"].replace("Z", "+00:00")) < when]
    return float(before[-1]["c"]) if before else None


def scan(api: Alpaca, hours: float = 18, symbols: list[str] | None = None, limit: int = 500) -> list[dict]:
    """Tagged headlines from the last `hours`, grouped by symbol, with the move since the first headline."""
    start = datetime.now(timezone.utc) - timedelta(hours=hours)
    news = api.news(symbols, start=start, limit=limit)
    by_sym: dict[str, dict] = {}
    for n in news:
        text = f"{n.get('headline', '')}. {n.get('summary', '')}"
        buys, negs = tag(text)
        for sym in n.get("symbols") or []:
            if not re.fullmatch(r"[A-Z]{1,5}(\.[AB])?", sym):
                continue  # foreign/numeric tickers (e.g. "2914") make the bars request fail
            e = by_sym.setdefault(sym, {"symbol": sym, "buy_tags": set(), "red_flag_tags": set(), "headlines": []})
            e["buy_tags"].update(buys)
            e["red_flag_tags"].update(negs)
            if len(e["headlines"]) < 5:
                e["headlines"].append({"time": n["created_at"], "headline": n.get("headline", ""),
                                       "source": n.get("source"), "buy_tags": buys, "red_flag_tags": negs})
    tagged = [e for e in by_sym.values() if e["buy_tags"]]
    if tagged:
        bars = api.bars([e["symbol"] for e in tagged], "5Min", start - timedelta(days=3),
                        datetime.now(timezone.utc) - timedelta(minutes=api.intraday_delay), api.intraday_feed)
        snaps = api.snapshots([e["symbol"] for e in tagged])
    out = []
    for e in tagged:
        first = min(datetime.fromisoformat(h["time"].replace("Z", "+00:00"))
                    for h in e["headlines"] if h["buy_tags"])
        p0 = price_at(bars.get(e["symbol"], []), first)
        last = float(((snaps.get(e["symbol"]) or {}).get("latestTrade") or {}).get("p") or 0) or None
        e.update(buy_tags=sorted(e["buy_tags"]), red_flag_tags=sorted(e["red_flag_tags"]),
                 news_time=first.isoformat(), price_at_news=p0, last_price=last,
                 run_since_news_pct=round(100 * (last / p0 - 1), 2) if p0 and last else None,
                 code_score=code_score(e["buy_tags"], e["red_flag_tags"]))
        out.append(e)
    out.sort(key=lambda e: -e["code_score"])
    return out


def run_since(api: Alpaca, symbol: str, news_time: str) -> float | None:
    """% move from the last price before the catalyst headline to now (code-measured, for the risk check)."""
    when = datetime.fromisoformat(news_time.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    bars = api.bars([symbol], "5Min", when - timedelta(days=3),
                    datetime.now(timezone.utc) - timedelta(minutes=api.intraday_delay), api.intraday_feed)
    p0 = price_at(bars.get(symbol, []), when)
    if not p0:
        return None
    return round(100 * (api.latest_trade(symbol) / p0 - 1), 2)


# ---- the agent's scores, read by the screen and the proposals -------------------------------

def scores_path(day: str):
    return DATA / "runs" / day / "catalyst-scores.json"


def scores(day: str) -> dict[str, dict]:
    """{symbol: {"score", "catalyst", "news_time", "add_to_watchlist", "notes"}} written by the catalyst analyst."""
    p = scores_path(day)
    if not p.exists():
        return {}
    try:
        rows = json.loads(p.read_text())
    except json.JSONDecodeError:
        return {}
    out = {}
    for r in rows if isinstance(rows, list) else []:
        sym = str(r.get("symbol", "")).upper()
        if sym:
            out[sym] = {**r, "symbol": sym, "score": max(min(int(r.get("score", 0)), 3), -2)}
    return out


def watchlist(day: str, max_adds: int = 3) -> dict[str, dict]:
    """Names the analyst asked to add to today's universe, best score first, capped in code."""
    adds = [r for r in scores(day).values() if r.get("add_to_watchlist") and r["score"] > 0]
    adds.sort(key=lambda r: -r["score"])
    return {r["symbol"]: r for r in adds[:max_adds]}
