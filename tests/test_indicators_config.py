import copy

import pytest

from bot import config
from bot.indicators import atr, rsi, sma, summarize


def bars(n, start=50.0, step=0.1):
    out, p = [], start
    for i in range(n):
        out.append({"t": f"2026-01-01T00:00:00Z", "o": p, "h": p + 1, "l": p - 1, "c": p, "v": 1_000_000})
        p += step
    return out


def test_sma_atr_rsi():
    assert sma([1, 2, 3, 4], 2) == 3.5
    assert sma([1], 2) is None
    b = bars(30, step=0)
    assert atr(b) == pytest.approx(2.0)
    assert rsi([float(x) for x in range(30)]) == 100.0


def test_summarize_needs_history():
    assert summarize(bars(100)) is None
    s = summarize(bars(260))
    assert s["close"] > s["sma50"] > s["sma200"]


def test_config_ceilings(cfg):
    bad = copy.deepcopy(cfg)
    bad["account"]["risk_per_trade_pct"] = 15
    with pytest.raises(config.ConfigError):
        config.validate(bad)
    bad = copy.deepcopy(cfg)
    bad["allowed"]["margin"] = True
    with pytest.raises(config.ConfigError):
        config.validate(bad)


def test_autonomous_refused_in_live(cfg):
    bad = copy.deepcopy(cfg)
    bad["mode"], bad["require_approval"] = "live", False
    with pytest.raises(config.ConfigError):
        config.validate(bad)
