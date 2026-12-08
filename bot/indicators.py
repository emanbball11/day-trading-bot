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


def summarize(bars: list[dict]) -> dict | None:
    """Everything the chart analyst and risk engine need, computed once."""
    if len(bars) < 210:
        return None
    closes = [b["c"] for b in bars]
    last = bars[-1]
    a = atr(bars)
    hi52 = max(b["h"] for b in bars[-252:])
    return {
        "date": last["t"][:10],
        "close": round(last["c"], 2),
        "sma20": round(sma(closes, 20), 2),
        "sma50": round(sma(closes, 50), 2),
        "sma200": round(sma(closes, 200), 2),
        "atr14": round(a, 2),
        "atr_pct": round(100 * a / last["c"], 2),
        "rsi14": round(rsi(closes), 1),
        "high_20d": round(max(b["h"] for b in bars[-20:]), 2),
        "low_20d": round(min(b["l"] for b in bars[-20:]), 2),
        "high_52w": round(hi52, 2),
        "pct_from_52w_high": round(100 * (last["c"] / hi52 - 1), 1),
        "return_1m_pct": round(100 * (closes[-1] / closes[-22] - 1), 1),
        "return_3m_pct": round(100 * (closes[-1] / closes[-64] - 1), 1),
        "avg_dollar_volume_20d": round(avg_dollar_volume(bars)),
        "volume_vs_20d_avg": round(last["v"] / (sum(b["v"] for b in bars[-20:]) / 20), 2),
        "last_10_closes": [round(c, 2) for c in closes[-10:]],
    }
