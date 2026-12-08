"""The code half of the scout: filter the universe down to liquid uptrending names."""
from __future__ import annotations

from .alpaca import Alpaca
from .indicators import summarize
from .state import universe


def run(cfg: dict, api: Alpaca, equity: float, held: set[str], recently_reviewed: set[str] = frozenset()) -> dict:
    en, ex, acct = cfg["entry"], cfg["exits"], cfg["account"]
    uni = universe(cfg)
    bars = api.daily_bars(sorted(uni), days=cfg["data"]["history_days"])
    max_affordable = equity * acct["max_position_pct"] / 100
    passed, counts = [], {"universe": len(uni), "no_data": 0, "price": 0, "liquidity": 0, "trend": 0,
                          "too_expensive": 0, "held": 0, "reviewed_recently": 0}
    for sym, info in uni.items():
        s = summarize(bars.get(sym, []))
        if not s:
            counts["no_data"] += 1
            continue
        if sym in held:
            counts["held"] += 1
            continue
        if sym in recently_reviewed:
            counts["reviewed_recently"] += 1
            continue
        if s["close"] < en["min_price"]:
            counts["price"] += 1
            continue
        if s["close"] > max_affordable:
            counts["too_expensive"] += 1
            continue
        if s["avg_dollar_volume_20d"] < en["min_avg_dollar_volume"]:
            counts["liquidity"] += 1
            continue
        if (en.get("require_above_sma50", True) and s["close"] < s["sma50"]) or \
                (en.get("require_above_sma200", True) and s["close"] < s["sma200"]):
            counts["trend"] += 1
            continue
        stop_dist = min(max(ex["stop_atr_multiple"] * s["atr14"], s["close"] * ex["min_stop_pct"] / 100),
                        s["close"] * ex["max_stop_pct"] / 100)
        s.update(symbol=sym, name=info["name"], sector=info["sector"], asset_type=info.get("asset_type", "stock"),
                 suggested_stop=round(s["close"] - stop_dist, 2),
                 suggested_first_target=round(s["close"] + ex["first_target_r"] * stop_dist, 2))
        # Rank: strong 3-month trend, not overextended above the 20-day average, near highs.
        ext = 100 * (s["close"] / s["sma20"] - 1)
        s["screen_score"] = round(s["return_3m_pct"] - 2 * max(ext - 5, 0) + 0.5 * s["pct_from_52w_high"], 2)
        passed.append(s)
    passed.sort(key=lambda x: -x["screen_score"])
    counts["passed"] = len(passed)
    # ETFs trend more slowly than single stocks, so they get reserved seats instead of
    # competing on raw momentum.
    n_etf = en.get("max_etf_candidates", 8)
    etfs = [c for c in passed if c["asset_type"] == "etf"][:n_etf]
    stocks = [c for c in passed if c["asset_type"] != "etf"][: en["max_candidates"] - len(etfs)]
    picks = sorted(stocks + etfs, key=lambda x: -x["screen_score"])
    return {"counts": counts, "max_affordable_price": round(max_affordable, 2), "candidates": picks}
