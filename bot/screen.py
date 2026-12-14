"""The code half of the scout: filter the universe down to liquid names moving up intraday.

Stage 1 uses cached daily history plus one live snapshot per symbol (cheap). Stage 2 pulls
5-minute bars only for the survivors, then checks VWAP and relative volume and ranks.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import catalysts, reviewed
from .alpaca import Alpaca, spread_pct
from .indicators import daily_summary, intraday_summary
from .paths import DATA
from .state import fractional_enabled, fractionable, universe

ET = ZoneInfo("America/New_York")


def daily_history(cfg: dict, api: Alpaca, symbols: list[str], today: str) -> dict[str, list[dict]]:
    """Completed daily bars, fetched once per day and cached in the state folder."""
    path = DATA / "cache" / f"daily-{today}.json"
    cached = json.loads(path.read_text()) if path.exists() else {}
    missing = [s for s in symbols if s not in cached]
    if missing:
        bars = api.daily_bars(missing, days=cfg["data"]["history_days"])
        for s in missing:
            cached[s] = [b for b in bars.get(s, []) if b["t"][:10] < today]
        path.parent.mkdir(parents=True, exist_ok=True)
        for old in path.parent.glob("daily-*.json"):
            if old != path:
                old.unlink()
        path.write_text(json.dumps(cached))
    return {s: cached.get(s, []) for s in symbols}


def suggested_stops(cfg: dict, price: float, atr5: float | None, atr_daily: float) -> dict:
    out = {}
    for style, a in (("intraday", atr5), ("swing", atr_daily)):
        e = cfg["exits"][style]
        dist = (a or 0) * e["stop_atr_multiple"]
        dist = min(max(dist, price * e["min_stop_pct"] / 100), price * e["max_stop_pct"] / 100)
        out[style] = {"stop": round(price - dist, 2),
                      "first_target": round(price + cfg["exits"]["first_target_r"] * dist, 2)}
    return out


def up_rule_ok(rule: str, price: float, prior_close: float, day_open: float | None, vwap: float | None) -> bool:
    """Is the stock moving the right way today?

    prior_close:  up on the day (the original rule).
    open_or_vwap: up from today's open OR above today's VWAP, which also lets in intraday reversals
                  on red days. Unknown open/VWAP counts as a fail for that half.
    """
    if rule == "prior_close":
        return price > prior_close
    return bool((day_open and price > day_open) or (vwap and price > vwap))


def trend_ok(en: dict, price: float, sma20: float) -> bool:
    """Price above its 20-day average, or at most entry.max_below_sma20_pct under it."""
    if not en.get("require_above_sma20", True):
        return True
    return price >= sma20 * (1 - float(en.get("max_below_sma20_pct", 0)) / 100)


def run(cfg: dict, api: Alpaca, equity: float, held: set[str], recently_reviewed: set[str] | dict = frozenset(),
        now: datetime | None = None) -> dict:
    """recently_reviewed: a set (always skipped) or reviewed.today_info() (skipped unless the name earns a
    second look; see reviewed.comeback_reason)."""
    en, acct = cfg["entry"], cfg["account"]
    now = now or datetime.now(ET)
    today = now.date().isoformat()
    up_rule = en.get("up_rule", "prior_close")
    uni = universe(cfg)
    extra = catalysts.watchlist(today, en.get("max_catalyst_adds", 3))  # names the catalyst analyst added from fresh news
    for sym, info in extra.items():
        uni.setdefault(sym, {"symbol": sym, "name": info.get("name", sym), "sector": "Unknown",
                             "asset_type": "stock"})
    symbols = sorted(uni)
    max_affordable = equity * acct["max_position_pct"] / 100
    counts = {"universe": len(uni), "no_data": 0, "held": 0, "reviewed_today": 0, "price": 0,
              "too_expensive": 0, "liquidity": 0, "not_up_today": 0, "trend": 0, "relative_volume": 0,
              "below_vwap": 0, "returning": 0}
    again_after = en.get("review_again_after_minutes")
    returning: dict[str, dict] = {}

    frac = fractionable(api) if fractional_enabled(cfg) else set()
    hist = daily_history(cfg, api, symbols, today)
    snaps = api.snapshots(symbols)
    stage1 = {}
    for sym in symbols:
        d = daily_summary(hist.get(sym, []), cfg["data"].get("min_history_bars", 60))
        snap = snaps.get(sym) or {}
        price = float((snap.get("latestTrade") or {}).get("p") or 0)
        if not d or not price:
            counts["no_data"] += 1
            continue
        if sym in held:
            counts["held"] += 1
            continue
        if sym in recently_reviewed:
            info = recently_reviewed.get(sym) if isinstance(recently_reviewed, dict) else None
            if not (info and again_after and reviewed.waited_enough(info, now, int(again_after))):
                counts["reviewed_today"] += 1
                continue
            returning[sym] = info  # may come back; checked against today's bars below
        if price < en["min_price"]:
            counts["price"] += 1
            continue
        if price > max_affordable and sym not in frac:  # fractional names stay in, intraday only
            counts["too_expensive"] += 1
            continue
        if d["avg_dollar_volume_20d"] < en["min_avg_dollar_volume"]:
            counts["liquidity"] += 1
            continue
        # Cheap first pass on the snapshot's daily bar (live feed); the 5-minute bars confirm below.
        bar = snap.get("dailyBar") or {}
        if up_rule == "open_or_vwap" and str(bar.get("t", ""))[:10] != today:
            bar = {}  # no bar for today yet: let stage 2 decide
        if up_rule == "prior_close" or bar:
            if not up_rule_ok(up_rule, price, d["prior_close"], bar.get("o"), bar.get("vw")):
                counts["not_up_today"] += 1
                continue
        if not trend_ok(en, price, d["sma20"]):
            counts["trend"] += 1
            continue
        stage1[sym] = (d, price, snap)

    # Prior session + today: enough 5-minute bars to warm up RSI and ATR without pulling days of data.
    prior = max((d["prior_date"] for d, _, _ in stage1.values()), default=today)
    start = datetime.fromisoformat(prior).replace(hour=9, minute=30, tzinfo=ET)
    bars5 = api.intraday_bars(sorted(stage1), start.astimezone(timezone.utc)) if stage1 else {}
    scores = catalysts.scores(today)
    passed = []
    for sym, (d, price, snap) in stage1.items():
        i = intraday_summary(bars5.get(sym, []), today, price, d, en.get("opening_range_minutes", 15))
        if not i:
            counts["no_data"] += 1
            continue
        back = None
        if sym in returning:
            back = reviewed.comeback_reason(returning[sym], price, i.get("vwap"))
            if not back:
                counts["reviewed_today"] += 1
                continue
        if not up_rule_ok(up_rule, price, d["prior_close"], i["day_open"], i["vwap"]):
            counts["not_up_today"] += 1
            continue
        if (i["relative_volume"] or 0) < en["min_relative_volume"]:
            counts["relative_volume"] += 1
            continue
        if en.get("require_above_vwap", True) and (i["vwap"] is None or price <= i["vwap"]):
            counts["below_vwap"] += 1
            continue
        info = uni[sym]
        c = {"symbol": sym, "name": info.get("name", sym), "sector": info.get("sector", "Unknown"),
             "asset_type": info.get("asset_type", "stock"), **i, **d,
             "iex_spread_pct": round(spread_pct(snap.get("latestQuote") or {}) or -1, 3),
             "suggested": suggested_stops(cfg, price, i["atr5"], d["atr14_daily"]),
             "catalyst": scores.get(sym),
             "fractional_only": price > max_affordable,
             "second_look": back}  # set when a name reviewed earlier today came back (why)
        if c["iex_spread_pct"] < 0:
            c["iex_spread_pct"] = None
        cat = (scores.get(sym) or {}).get("score", 0)
        move = max(i["gain_today_pct"], i["gain_from_open_pct"])  # a reversal off a gap down counts too
        c["screen_score"] = round(move + 3 * i["relative_volume"]
                                  - 2 * max((i["pct_above_vwap"] or 0) - 4, 0) + cat, 2)
        passed.append(c)
    passed.sort(key=lambda x: -x["screen_score"])
    counts["passed"] = len(passed)
    counts["returning"] = sum(1 for c in passed if c.get("second_look"))
    n_etf = en.get("max_etf_candidates", 4)
    etfs = [c for c in passed if c["asset_type"] == "etf"][:n_etf]
    stocks = [c for c in passed if c["asset_type"] != "etf"][: en["max_candidates"] - len(etfs)]
    picks = sorted(stocks + etfs, key=lambda x: -x["screen_score"])
    for c in picks:  # the spread the risk manager will check (all exchanges, recent minutes)
        try:
            c["spread_pct"] = api.typical_spread_pct(c["symbol"])
        except Exception:  # noqa: BLE001
            c["spread_pct"] = None
    return {"counts": counts, "max_affordable_price": round(max_affordable, 2), "time": now.strftime("%H:%M"),
            "candidates": picks}
