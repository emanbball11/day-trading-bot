from datetime import date, time

import pytest

from bot.risk import (AccountState, Idea, Position, evaluate, evaluate_batch, overnight_keepers,
                      planned_exit_date, trailing_stop)

TODAY = date(2026, 12, 7)  # a Monday


def state(**kw):
    base = dict(equity=500.0, cash=500.0, positions=[], peak_equity=500.0, equity_5d_ago=500.0,
                trades_today=0, regime_bull=True, equity_day_open=500.0)
    base.update(kw)
    return AccountState(**base)


def idea(**kw):
    # $20 stock, intraday stop 2% below, target 2.5R
    base = dict(symbol="XYZ", sector="Industrials", entry=20.0, stop=19.6, conviction=7,
                skeptic_veto=False, next_earnings="2027-02-01", target=21.0, style="intraday", spread_pct=0.05)
    base.update(kw)
    return Idea(**base)


def test_worked_example_500_account(cfg):
    d = evaluate(cfg, state(), idea(), TODAY)
    assert d.approved, d.reasons
    # risk budget 3% of 500 = 15; 0.40 risk/share -> 37 shares; 40% cap = $200 -> 10 shares
    assert d.qty == 10
    assert d.risk_dollars == pytest.approx(4.0)
    assert [l.qty for l in d.legs] == [5, 5]
    assert d.legs[0].take_profit == pytest.approx(20.8)   # 2R
    assert d.legs[1].take_profit == pytest.approx(21.2)   # 3R


def test_loss_never_exceeds_risk_budget(cfg):
    for entry, stop, style in [(6, 5.9, "intraday"), (25, 24.4, "intraday"), (60, 57, "swing"), (140, 133, "swing")]:
        d = evaluate(cfg, state(), idea(entry=entry, stop=stop, style=style, target=entry + 3 * (entry - stop)), TODAY)
        assert d.approved, (entry, d.reasons)
        assert d.risk_dollars <= 500 * 0.03 + 1e-9
        assert d.cost <= 500 * 0.40 + 1e-9


def test_expensive_stock_rejected(cfg):
    d = evaluate(cfg, state(), idea(entry=400, stop=392, target=420), TODAY)
    assert not d.approved and any("0 shares" in r for r in d.reasons)


def test_stop_bands_by_style(cfg):
    assert any("max for intraday is 3" in r for r in evaluate(cfg, state(), idea(stop=19.0), TODAY).reasons)
    assert any("min for intraday is 1" in r for r in evaluate(cfg, state(), idea(stop=19.9), TODAY).reasons)
    assert evaluate(cfg, state(), idea(stop=19.0, target=22.5, style="swing"), TODAY).approved  # 5% swing stop
    assert any("min for swing is 3" in r for r in evaluate(cfg, state(), idea(style="swing"), TODAY).reasons)
    assert any("max for swing is 6" in r for r in
               evaluate(cfg, state(), idea(stop=18.6, target=24, style="swing"), TODAY).reasons)
    assert not evaluate(cfg, state(), idea(style="daytrade"), TODAY).approved


def test_reward_risk_and_conviction(cfg):
    assert not evaluate(cfg, state(), idea(target=20.7), TODAY).approved
    assert evaluate(cfg, state(), idea(conviction=5), TODAY).approved
    assert not evaluate(cfg, state(), idea(conviction=4), TODAY).approved
    assert not evaluate(cfg, state(), idea(skeptic_veto=True), TODAY).approved


def test_earnings_inside_the_hold(cfg):
    assert not evaluate(cfg, state(), idea(next_earnings="2026-12-07"), TODAY).approved
    assert evaluate(cfg, state(), idea(next_earnings="2026-12-08"), TODAY).approved          # intraday: after today
    assert not evaluate(cfg, state(), idea(next_earnings="2026-12-09", style="swing", stop=19.2, target=22), TODAY).approved
    assert evaluate(cfg, state(), idea(next_earnings="2026-12-10", style="swing", stop=19.2, target=22), TODAY).approved
    assert not evaluate(cfg, state(), idea(next_earnings=None), TODAY).approved
    assert planned_exit_date("swing", date(2026, 12, 11)) == date(2026, 12, 15)  # Fri -> Tue


def test_spread_check(cfg):
    assert not evaluate(cfg, state(), idea(spread_pct=0.25), TODAY).approved
    assert not evaluate(cfg, state(), idea(spread_pct=None), TODAY).approved
    assert evaluate(cfg, state(), idea(spread_pct=0.2), TODAY).approved


def test_catalyst_run_limit(cfg):
    assert evaluate(cfg, state(), idea(catalyst="insider_buy", catalyst_run_pct=3.0), TODAY).approved
    assert not evaluate(cfg, state(), idea(catalyst="insider_buy", catalyst_run_pct=5.0), TODAY).approved
    assert not evaluate(cfg, state(), idea(catalyst="13d", catalyst_run_pct=None), TODAY).approved


def test_kill_switch_daily_stop_and_5day_pause(cfg):
    assert not evaluate(cfg, state(equity=395, cash=395, peak_equity=500, equity_day_open=396), idea(), TODAY).approved
    assert not evaluate(cfg, state(equity=474, cash=474, equity_day_open=500), idea(), TODAY).approved  # -5.2% today
    assert evaluate(cfg, state(equity=480, cash=480, equity_day_open=500, equity_5d_ago=500), idea(), TODAY).approved
    assert not evaluate(cfg, state(equity=480, cash=480, equity_day_open=480, equity_5d_ago=525), idea(), TODAY).approved
    assert not evaluate(cfg, state(halted_reason="tripped"), idea(), TODAY).approved
    assert not evaluate(cfg, state(daily_stop_reason="down 5%"), idea(), TODAY).approved
    cfg["mode"] = "halt"
    assert not evaluate(cfg, state(), idea(), TODAY).approved


def test_entry_window(cfg):
    assert not evaluate(cfg, state(clock=time(9, 35)), idea(), TODAY).approved
    assert evaluate(cfg, state(clock=time(9, 40)), idea(), TODAY).approved
    assert evaluate(cfg, state(clock=time(15, 19)), idea(), TODAY).approved
    assert not evaluate(cfg, state(clock=time(15, 20)), idea(), TODAY).approved


def test_weak_spy_blocks_intraday_only(cfg):
    assert not evaluate(cfg, state(spy_weak_today=True), idea(), TODAY).approved
    assert evaluate(cfg, state(spy_weak_today=True), idea(style="swing", stop=19.2, target=22), TODAY).approved


def test_drawdown_halves_size(cfg):
    d = evaluate(cfg, state(equity=445, cash=445, peak_equity=500, equity_5d_ago=450, equity_day_open=450),
                 idea(), TODAY)
    assert d.approved, d.reasons
    assert d.qty < evaluate(cfg, state(), idea(), TODAY).qty


def test_bear_market_limits(cfg):
    held = [Position("AAA", 100, "Energy"), Position("BBB", 100, "Utilities")]
    d = evaluate(cfg, state(regime_bull=False, positions=held, cash=300), idea(), TODAY)
    assert not d.approved and any("max is 2" in r for r in d.reasons)


def test_position_and_sector_limits(cfg):
    held = [Position(s, 50, f"S{s}") for s in ("A", "B", "C", "D")]
    assert not evaluate(cfg, state(positions=held, cash=300), idea(), TODAY).approved
    d = evaluate(cfg, state(positions=[Position("A", 230, "Industrials")], cash=270), idea(), TODAY)
    assert d.approved and d.qty == 1  # sector cap 250 - 230 held = 20 of room -> one $20 share
    d = evaluate(cfg, state(positions=[Position("A", 240, "Industrials")], cash=260), idea(), TODAY)
    assert not d.approved and any("sector cap" in r for r in d.reasons)


def test_already_holding(cfg):
    assert not evaluate(cfg, state(positions=[Position("XYZ", 80, "Industrials")], cash=420), idea(), TODAY).approved


def test_cash_floor(cfg):
    assert not evaluate(cfg, state(cash=60), idea(), TODAY).approved  # 60 - 50 floor -> 0 shares at $20


def test_daily_trade_cap(cfg):
    assert evaluate(cfg, state(trades_today=5), idea(), TODAY).approved
    assert not evaluate(cfg, state(trades_today=6), idea(), TODAY).approved


def test_batch_respects_limits_across_ideas(cfg):
    ideas = [idea(symbol=s, sector=f"Sec{s}", conviction=c) for s, c in (("A", 7), ("B", 9), ("C", 8))]
    ds = evaluate_batch(cfg, state(trades_today=4), ideas, TODAY)
    assert [d.symbol for d in ds if d.approved] == ["B", "C"]  # best conviction first, daily cap of 6


def test_etf_skips_earnings_check(cfg):
    assert evaluate(cfg, state(), idea(asset_type="etf", next_earnings=None), TODAY).approved


def test_overnight_keepers(cfg):
    h = [{"symbol": "A", "style": "swing", "market_value": 150, "unrealized_pl": 6},
         {"symbol": "B", "style": "swing", "market_value": 100, "unrealized_pl": 1},
         {"symbol": "C", "style": "swing", "market_value": 100, "unrealized_pl": 0},
         {"symbol": "D", "style": "intraday", "market_value": 50, "unrealized_pl": 9},
         {"symbol": "E", "style": "swing", "market_value": 50, "unrealized_pl": -1}]
    # 50% of 500 = 250 room: A (150) + B (100) fit; C would exceed both the room and the 2-position cap
    assert overnight_keepers(cfg, 500, h) == {"A", "B"}
    assert overnight_keepers(cfg, 500, [h[2]]) == {"C"}  # flat counts
    assert overnight_keepers(cfg, 500, [h[3], h[4]]) == set()


def test_trailing_stop(cfg):
    # no move before +1R
    assert trailing_stop(cfg, "intraday", 19.6, 20, 0.4, 20.3, 20.2, 0.05, 1.0, 19.5) == 19.6
    # +1R reached: trail 2 x 5-min ATR below the price, capped at 99% of it
    assert trailing_stop(cfg, "intraday", 19.6, 20, 0.4, 20.6, 20.6, 0.15, 1.0, 19.5) == pytest.approx(20.3, abs=0.011)
    assert trailing_stop(cfg, "intraday", 19.6, 20, 0.4, 20.5, 20.45, 0.05, 1.0, 19.5) == pytest.approx(20.25)  # 1% cap binds
    # swing trails 1.5 x daily ATR below the last close, floored at breakeven
    assert trailing_stop(cfg, "swing", 19.0, 20, 1.0, 21.2, 21.0, 0.05, 1.0, 21.0) == pytest.approx(20.0)
    # never above 99% of price, never down
    assert trailing_stop(cfg, "intraday", 20.0, 20, 0.4, 21, 20.5, 0.001, 1.0, 20.5) == pytest.approx(20.3, abs=0.011)
    assert trailing_stop(cfg, "intraday", 20.4, 20, 0.4, 21, 20.2, 0.5, 1.0, 20.2) == 20.4


def frac_cfg(cfg, on=True):
    cfg["account"]["fractional"] = {"enabled": on, "min_cost": 10}
    return cfg


def test_fractional_only_for_expensive_intraday(cfg):
    big = dict(entry=400, stop=392, target=420, fractionable=True)
    assert not evaluate(frac_cfg(cfg, False), state(), idea(**big), TODAY).approved      # switched off
    d = evaluate(frac_cfg(cfg), state(), idea(**big), TODAY)
    assert d.approved and d.fractional, d.reasons
    # 40% cap = $200 -> 0.5 shares; risk 0.5 x 8 = $4
    assert d.qty == pytest.approx(0.5) and d.cost == pytest.approx(200) and d.risk_dollars == pytest.approx(4)
    assert d.target == pytest.approx(416) and len(d.legs) == 1
    swing = evaluate(cfg, state(), idea(entry=400, stop=380, target=440, fractionable=True, style="swing"), TODAY)
    assert not swing.approved and any("intraday trades only" in r for r in swing.reasons)
    assert not evaluate(cfg, state(), idea(entry=400, stop=392, target=420, fractionable=False), TODAY).approved
    # whole shares still used whenever one share fits
    d = evaluate(cfg, state(), idea(), TODAY)
    assert d.approved and not d.fractional and d.qty == 10


def test_fractional_respects_bear_halving_and_min_cost(cfg):
    frac_cfg(cfg)
    d = evaluate(cfg, state(regime_bull=False), idea(entry=400, stop=392, target=420, fractionable=True), TODAY)
    assert d.approved and d.qty == pytest.approx(0.25)  # $100 in a bearish market
    d = evaluate(cfg, state(cash=58), idea(entry=400, stop=392, target=420, fractionable=True), TODAY)
    assert not d.approved and any("minimum" in r for r in d.reasons)  # $8 above the cash floor < $10 minimum


def test_nearer_first_target_after_11(cfg):
    early = evaluate(cfg, state(), idea(), TODAY, time(10, 59))
    late = evaluate(cfg, state(), idea(), TODAY, time(11, 0))
    assert early.legs[0].take_profit == pytest.approx(20.8)   # 2R
    assert late.legs[0].take_profit == pytest.approx(20.6)    # 1.5R
    assert late.legs[1].take_profit == pytest.approx(21.2)    # runner unchanged at 3R
    assert any("1.5R" in n for n in late.notes)
    swing = evaluate(cfg, state(), idea(style="swing", stop=19.2, target=21.6), TODAY, time(13, 0))
    assert swing.legs[0].take_profit == pytest.approx(20.0 + 2 * 0.8)  # swing keeps 2R
