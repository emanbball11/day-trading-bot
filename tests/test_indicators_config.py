import copy

import pytest

from bot import config
from bot.catalysts import code_score, tag
from bot.indicators import atr, daily_summary, expected_volume_fraction, intraday_summary, rsi, sma, vwap


def bars(n, start=50.0, step=0.1):
    out, p = [], start
    for i in range(n):
        out.append({"t": "2026-01-01T00:00:00Z", "o": p, "h": p + 1, "l": p - 1, "c": p, "v": 1_000_000})
        p += step
    return out


def test_sma_atr_rsi():
    assert sma([1, 2, 3, 4], 2) == 3.5
    assert sma([1], 2) is None
    assert atr(bars(30, step=0)) == pytest.approx(2.0)
    assert rsi([float(x) for x in range(30)]) == 100.0


def test_daily_summary_needs_60_bars():
    assert daily_summary(bars(59)) is None
    s = daily_summary(bars(80))
    assert s["prior_close"] > s["sma20"] and s["avg_volume_20d"] == 1_000_000


def test_volume_profile():
    assert expected_volume_fraction(0) == 0
    assert expected_volume_fraction(390) == 1.0
    assert expected_volume_fraction(30) == pytest.approx(0.12)
    assert 0.12 < expected_volume_fraction(45) < 0.19


def five_min(day, start_hm, n, price=20.0, step=0.02, vol=10_000):
    out, p = [], price
    h, m = start_hm
    for _ in range(n):
        # Eastern 09:30 = 14:30 UTC in December
        out.append({"t": f"{day}T{h + 5:02d}:{m:02d}:00Z", "o": p, "h": p + 0.05, "l": p - 0.05, "c": p + step,
                    "v": vol, "vw": p})
        p += step
        m += 5
        if m == 60:
            h, m = h + 1, 0
    return out


def test_intraday_summary():
    prior = five_min("2026-12-04", (9, 30), 78)
    pre = five_min("2026-12-07", (8, 0), 6, price=20.5)
    today = five_min("2026-12-07", (9, 30), 12, price=21.0, vol=40_000)
    daily = {"prior_close": 20.5, "avg_volume_20d": 1_000_000}
    s = intraday_summary(prior + pre + today, "2026-12-07", 21.3, daily)
    assert s["day_open"] == 21.0
    assert s["opening_range_high"] == pytest.approx(21.09)   # first 3 bars
    assert s["premarket_high"] == pytest.approx(20.65)
    assert s["vwap"] == pytest.approx(vwap(today))
    assert s["gain_today_pct"] == pytest.approx(3.9, abs=0.01)
    # 480k shares in the first hour vs 19% of 1M expected -> 2.5x
    assert s["relative_volume"] == pytest.approx(480_000 / 190_000, abs=0.01)
    assert intraday_summary(prior, "2026-12-07", 21.3, daily) is None


def test_catalyst_tags():
    b, n = tag("Director John Smith buys 50,000 shares of Acme")
    assert "insider_buy" in b and code_score(b, n) == 2
    b, n = tag("FMR LLC Discloses 10.8% Stake in Zevra Therapeutics (13G)")
    assert {"13g", "stake"} <= set(b) and code_score(b, n) == 3
    b, n = tag("Director Reports Stock Acquisition and Restricted Stock Details")
    assert "insider_buy" not in b
    b, n = tag("New Street Research Upgrades KLA Corporation to Buy")
    assert b == []
    b, n = tag("Acme announces $500 million public offering")
    assert "offering" in n
    b, n = tag("FTC files lawsuit to block Cintas acquisition of UniFirst")
    assert "legal" in n and code_score(b, n) == 0


def test_config_ceilings(cfg):
    for path, val in ((("account", "risk_per_trade_pct"), 3.5), (("account", "max_position_pct"), 60),
                      (("circuit_breakers", "drawdown_kill_switch_pct"), 35)):
        bad = copy.deepcopy(cfg)
        bad[path[0]][path[1]] = val
        with pytest.raises(config.ConfigError):
            config.validate(bad)
    bad = copy.deepcopy(cfg)
    bad["exits"]["swing"]["max_stop_pct"] = 25
    with pytest.raises(config.ConfigError):
        config.validate(bad)
    bad = copy.deepcopy(cfg)
    bad["exits"]["swing"]["max_hold_hours"] = 72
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


def test_approved_values(cfg):
    a, cb, en = cfg["account"], cfg["circuit_breakers"], cfg["entry"]
    assert (a["risk_per_trade_pct"], a["max_position_pct"], a["max_open_positions"], a["max_new_trades_per_day"]) == (3.0, 40, 4, 6)
    assert (cb["daily_loss_stop_pct"], cb["drawdown_kill_switch_pct"], en["min_conviction"]) == (5, 20, 6)
    assert cfg["require_approval"] is False and cfg["mode"] == "paper"
