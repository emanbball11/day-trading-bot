from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from bot import config, screen
from bot.screen import trend_ok, up_rule_ok

ET = ZoneInfo("America/New_York")
TODAY = "2026-12-14"


def test_up_rule_prior_close():
    assert up_rule_ok("prior_close", 101, 100, None, None)
    assert not up_rule_ok("prior_close", 99, 100, 95, 96)


def test_up_rule_open_or_vwap_lets_in_reversals():
    # down on the day but up from a gap-down open
    assert up_rule_ok("open_or_vwap", 99, 100, 97, 99.5)
    # down on the day, below the open, but above VWAP
    assert up_rule_ok("open_or_vwap", 98, 100, 99, 97.5)
    # fading: below open and VWAP even though up on the day
    assert not up_rule_ok("open_or_vwap", 101, 100, 102, 101.5)
    # missing open and VWAP fails
    assert not up_rule_ok("open_or_vwap", 101, 100, None, None)


def test_trend_tolerance():
    en = {"require_above_sma20": True, "max_below_sma20_pct": 3}
    assert trend_ok(en, 97.1, 100)
    assert not trend_ok(en, 96.9, 100)
    assert not trend_ok({"require_above_sma20": True}, 99.9, 100)
    assert trend_ok({"require_above_sma20": False}, 50, 100)


def test_config_values(cfg):
    en = cfg["entry"]
    assert en["min_conviction"] == 5
    assert en["min_relative_volume"] == 1.2
    assert en["up_rule"] == "open_or_vwap"
    assert en["max_below_sma20_pct"] == 3


@pytest.mark.parametrize("key,value", [("up_rule", "anything"), ("max_below_sma20_pct", 25),
                                       ("min_conviction", 4)])
def test_config_rejects_bad_entry_values(cfg, key, value):
    cfg["entry"][key] = value
    with pytest.raises(config.ConfigError):
        config.validate(cfg)


def daily_bars(close=100.0, n=60):
    start = datetime(2026, 9, 1, tzinfo=timezone.utc)
    return [{"t": (start + timedelta(days=i)).isoformat().replace("+00:00", "Z"), "o": close, "h": close + 1,
             "l": close - 1, "c": close, "v": 1_000_000} for i in range(n)]


def bars5(open_, last, vol):
    """Today's regular-session 5-minute bars 9:30-10:25 ET, drifting from open_ to last."""
    out = []
    for k in range(12):
        t = datetime(2026, 12, 14, 9, 30, tzinfo=ET) + timedelta(minutes=5 * k)
        p = open_ + (last - open_) * k / 11
        out.append({"t": t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "o": p, "h": p + 0.1,
                    "l": p - 0.1, "c": p, "v": vol, "vw": p})
    return out


class FakeApi:
    def __init__(self, snaps, intraday):
        self._snaps, self._intraday = snaps, intraday

    def snapshots(self, symbols):
        return {s: self._snaps[s] for s in symbols if s in self._snaps}

    def intraday_bars(self, symbols, start):
        return {s: self._intraday[s] for s in symbols if s in self._intraday}

    def typical_spread_pct(self, symbol):
        return 0.05


def test_screen_passes_reversal_and_rejects_fade(cfg, monkeypatch):
    # prior close 100 everywhere, 20-day average 100
    uni = {s: {"symbol": s, "name": s, "sector": "Tech", "asset_type": "stock"} for s in ("REV", "FADE", "DOWN")}
    monkeypatch.setattr(screen, "universe", lambda c: dict(uni))
    monkeypatch.setattr(screen, "daily_history", lambda c, a, syms, today: {s: daily_bars() for s in syms})
    monkeypatch.setattr(screen.catalysts, "watchlist", lambda day, n: {})
    monkeypatch.setattr(screen.catalysts, "scores", lambda day: {})
    cfg["account"]["fractional"]["enabled"] = False
    day = TODAY + "T05:00:00Z"
    snaps = {
        # gapped down to 97, climbed back to 99: down on the day, up from the open
        "REV": {"latestTrade": {"p": 99.0}, "dailyBar": {"t": day, "o": 97.0, "vw": 98.0}},
        # gapped up to 103, faded to 101: up on the day but below open and VWAP
        "FADE": {"latestTrade": {"p": 101.0}, "dailyBar": {"t": day, "o": 103.0, "vw": 102.0}},
        # 5% under its 20-day average: fails the trend filter even though it's up from the open
        "DOWN": {"latestTrade": {"p": 95.0}, "dailyBar": {"t": day, "o": 94.0, "vw": 94.5}},
    }
    # 20-day average volume 1M; ~19% of it by 10:30 is ~190k; 12 bars x 30k = 360k -> rel vol ~1.9
    intraday = {"REV": bars5(97.0, 99.0, 30_000), "FADE": bars5(103.0, 101.0, 30_000),
                "DOWN": bars5(94.0, 95.0, 30_000)}
    now = datetime(2026, 12, 14, 10, 42, tzinfo=ET)
    out = screen.run(cfg, FakeApi(snaps, intraday), 500.0, set(), now=now)
    assert [c["symbol"] for c in out["candidates"]] == ["REV"]
    assert out["counts"]["not_up_today"] == 1
    assert out["counts"]["trend"] == 1
    rev = out["candidates"][0]
    assert rev["gain_today_pct"] < 0 < rev["gain_from_open_pct"]
