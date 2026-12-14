"""Plain indicator math on Alpaca daily bars (dicts with o, h, l, c, v, t)."""
from __future__ import annotations


def sma(values: list[float], n: int) -> float | None:
    if len(values) < n:
        return None
    return sum(values[-n:]) / n


def atr(bars: list[dict], n: int = 14) -> float | None:
    """Wilder's average true range."""
    if len(bars) < n + 1:
        return None
    trs = []
    for prev, cur in zip(bars[:-1], bars[1:]):
        trs.append(max(cur["h"] - cur["l"], abs(cur["h"] - prev["c"]), abs(cur["l"] - prev["c"])))
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def rsi(closes: list[float], n: int = 14) -> float | None:
    if len(closes) < n + 1:
        return None
    gains, losses = 0.0, 0.0
    for prev, cur in zip(closes[:n], closes[1:n + 1]):
        d = cur - prev
        gains += max(d, 0)
        losses += max(-d, 0)
    avg_g, avg_l = gains / n, losses / n
    for prev, cur in zip(closes[n:-1], closes[n + 1:]):
        d = cur - prev
        avg_g = (avg_g * (n - 1) + max(d, 0)) / n
        avg_l = (avg_l * (n - 1) + max(-d, 0)) / n
    if avg_l == 0:
        return 100.0
    return 100 - 100 / (1 + avg_g / avg_l)


def avg_dollar_volume(bars: list[dict], n: int = 20) -> float | None:
    if len(bars) < n:
        return None
    return sum(b["c"] * b["v"] for b in bars[-n:]) / n


def daily_summary(bars: list[dict], min_bars: int = 60) -> dict | None:
    """Daily context: trend, daily ATR, prior day's range. Bars are completed days, oldest first."""
    if len(bars) < min_bars:
        return None
    closes = [b["c"] for b in bars]
    last = bars[-1]
    a = atr(bars)
    return {
        "prior_date": last["t"][:10],
        "prior_close": round(last["c"], 2),
        "prior_high": round(last["h"], 2),
        "prior_low": round(last["l"], 2),
        "sma20": round(sma(closes, 20), 2),
        "sma50": round(sma(closes, 50), 2) if len(closes) >= 50 else None,
        "atr14_daily": round(a, 2),
        "atr_pct_daily": round(100 * a / last["c"], 2),
        "rsi14_daily": round(rsi(closes), 1),
        "high_20d": round(max(b["h"] for b in bars[-20:]), 2),
        "avg_dollar_volume_20d": round(avg_dollar_volume(bars)),
        "avg_volume_20d": round(sum(b["v"] for b in bars[-20:]) / 20),
        "return_1m_pct": round(100 * (closes[-1] / closes[-22] - 1), 1),
    }


# Typical share of a day's volume traded by N minutes after the 9:30 open (volume is U-shaped:
# heavy at the open and close). Linear interpolation between points.
VOLUME_PROFILE = [(0, 0.0), (15, 0.07), (30, 0.12), (60, 0.19), (120, 0.31), (180, 0.41),
                  (240, 0.51), (300, 0.62), (360, 0.80), (390, 1.0)]


def expected_volume_fraction(minutes_since_open: float) -> float:
    m = max(0.0, min(390.0, minutes_since_open))
    for (m0, f0), (m1, f1) in zip(VOLUME_PROFILE[:-1], VOLUME_PROFILE[1:]):
        if m <= m1:
            return f0 + (f1 - f0) * (m - m0) / (m1 - m0)
    return 1.0


def vwap(bars: list[dict]) -> float | None:
    vol = sum(b["v"] for b in bars)
    if not vol:
        return None
    return sum(b.get("vw", (b["h"] + b["l"] + b["c"]) / 3) * b["v"] for b in bars) / vol


def _et(ts: str):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York"))


def split_sessions(bars: list[dict], day: str) -> tuple[list[dict], list[dict], list[dict]]:
    """(earlier regular-session bars, today's pre-market bars, today's regular-session bars)."""
    earlier, pre, today = [], [], []
    for b in bars:
        t = _et(b["t"])
        hm = t.hour * 60 + t.minute
        regular = 9 * 60 + 30 <= hm < 16 * 60
        if t.date().isoformat() == day:
            if hm < 9 * 60 + 30 and hm >= 4 * 60:
                pre.append(b)
            elif regular:
                today.append(b)
        elif regular:
            earlier.append(b)
    return earlier, pre, today


def intraday_summary(bars5: list[dict], day: str, price: float, daily: dict,
                     opening_range_minutes: int = 15) -> dict | None:
    """Intraday picture from 5-minute bars (may lag a few minutes on the free data plan) and the live price."""
    earlier, pre, today = split_sessions(bars5, day)
    if not today:
        return None
    regular = earlier + today
    closes = [b["c"] for b in regular]
    n_or = max(1, opening_range_minutes // 5)
    or_bars = today[:n_or]
    vw = vwap(today)
    a5 = atr(regular)
    last_t = _et(today[-1]["t"])
    mins = (last_t.hour * 60 + last_t.minute + 5) - (9 * 60 + 30)  # through the end of the last bar
    vol_today = sum(b["v"] for b in today)
    exp = daily["avg_volume_20d"] * expected_volume_fraction(mins)
    day_open = today[0]["o"]
    return {
        "price": round(price, 2),
        "day_open": round(day_open, 2),
        "day_high": round(max([b["h"] for b in today] + [price]), 2),
        "day_low": round(min([b["l"] for b in today] + [price]), 2),
        "gain_today_pct": round(100 * (price / daily["prior_close"] - 1), 2),
        "gain_from_open_pct": round(100 * (price / day_open - 1), 2) if day_open else 0.0,
        "vwap": round(vw, 2) if vw else None,
        "pct_above_vwap": round(100 * (price / vw - 1), 2) if vw else None,
        "opening_range_high": round(max(b["h"] for b in or_bars), 2),
        "opening_range_low": round(min(b["l"] for b in or_bars), 2),
        "premarket_high": round(max(b["h"] for b in pre), 2) if pre else None,
        "atr5": round(a5, 3) if a5 else None,
        "atr5_pct": round(100 * a5 / price, 2) if a5 else None,
        "rsi5": round(rsi(closes), 1) if rsi(closes) is not None else None,
        "relative_volume": round(vol_today / exp, 2) if exp else None,
        "bars_through": last_t.strftime("%H:%M"),
        "last_6_closes_5m": [round(c, 2) for c in closes[-6:]],
    }
