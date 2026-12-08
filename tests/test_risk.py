from datetime import date

import pytest

from bot.risk import AccountState, Idea, Position, evaluate, evaluate_batch, trading_days_between

TODAY = date(2026, 12, 7)  # a Monday


def state(**kw):
    base = dict(equity=500.0, cash=500.0, positions=[], peak_equity=500.0, equity_5d_ago=500.0,
                trades_last_7d=0, regime_bull=True)
    base.update(kw)
    return AccountState(**base)


def idea(**kw):
    base = dict(symbol="XYZ", sector="Industrials", entry=40.0, stop=36.8, conviction=8,
                skeptic_veto=False, next_earnings="2027-02-01", target=48.0)
    base.update(kw)
    return Idea(**base)


def test_worked_example_500_account(cfg):
    d = evaluate(cfg, state(), idea(), TODAY)
    assert d.approved, d.reasons
    # risk budget 1.5% of 500 = 7.50; 3.20 risk/share -> 2 shares; position cap 150 -> 3 shares
    assert d.qty == 2
    assert d.risk_dollars == pytest.approx(6.40)
    assert [l.qty for l in d.legs] == [1, 1]
    assert d.legs[0].take_profit == pytest.approx(46.40)   # 2R
    assert d.legs[1].take_profit == pytest.approx(52.80)   # 4R


def test_loss_never_exceeds_risk_budget(cfg):
    for entry, stop in [(12, 11.2), (25, 23.5), (60, 55), (140, 130)]:
        d = evaluate(cfg, state(), idea(entry=entry, stop=stop, target=entry + 3 * (entry - stop)), TODAY)
        if d.approved:
            assert d.risk_dollars <= 500 * 0.015 + 1e-9
            assert d.cost <= 500 * 0.30 + 1e-9


def test_expensive_stock_rejected(cfg):
    d = evaluate(cfg, state(), idea(entry=400, stop=370, target=470), TODAY)
    assert not d.approved
    assert any("0 shares" in r for r in d.reasons)


def test_stop_too_wide_and_too_tight(cfg):
    assert any("max is 10" in r for r in evaluate(cfg, state(), idea(stop=34), TODAY).reasons)
    assert any("too tight" in r for r in evaluate(cfg, state(), idea(stop=39.5), TODAY).reasons)


def test_reward_risk_and_conviction(cfg):
    assert not evaluate(cfg, state(), idea(target=44), TODAY).approved
    assert not evaluate(cfg, state(), idea(conviction=6), TODAY).approved
    assert not evaluate(cfg, state(), idea(skeptic_veto=True), TODAY).approved


def test_earnings_blackout(cfg):
    assert not evaluate(cfg, state(), idea(next_earnings="2026-12-14"), TODAY).approved
    assert not evaluate(cfg, state(), idea(next_earnings=None), TODAY).approved
    assert evaluate(cfg, state(), idea(next_earnings="2026-12-28"), TODAY).approved


def test_kill_switch_and_weekly_pause(cfg):
    assert not evaluate(cfg, state(equity=420, cash=420, peak_equity=500), idea(), TODAY).approved
    assert not evaluate(cfg, state(equity=470, cash=470, equity_5d_ago=495), idea(), TODAY).approved
    assert not evaluate(cfg, state(halted_reason="tripped"), idea(), TODAY).approved
    cfg["mode"] = "halt"
    assert not evaluate(cfg, state(), idea(), TODAY).approved


def test_drawdown_halves_size(cfg):
    d = evaluate(cfg, state(equity=455, cash=455, peak_equity=500, equity_5d_ago=460),
                 idea(entry=20, stop=18.8, target=24), TODAY)
    assert d.approved, d.reasons
    full = evaluate(cfg, state(), idea(entry=20, stop=18.8, target=24), TODAY)
    assert d.qty < full.qty


def test_bear_market_limits(cfg):
    held = [Position("AAA", 100, "Energy")]
    d = evaluate(cfg, state(regime_bull=False, positions=held, cash=400), idea(), TODAY)
    assert not d.approved and any("max is 1" in r for r in d.reasons)


def test_position_and_sector_limits(cfg):
    held = [Position(s, 100, f"S{s}") for s in ("A", "B", "C")]
    assert not evaluate(cfg, state(positions=held, cash=200), idea(), TODAY).approved
    same_sector = [Position("A", 150, "Industrials")]
    d = evaluate(cfg, state(positions=same_sector, cash=350), idea(entry=20, stop=18.8, target=24), TODAY)
    assert d.approved and d.qty == 1  # sector cap 175 - 150 held = 25 of room -> one $20 share
    d = evaluate(cfg, state(positions=[Position("A", 170, "Industrials")], cash=330),
                 idea(entry=20, stop=18.8, target=24), TODAY)
    assert not d.approved and any("sector cap" in r for r in d.reasons)


def test_already_holding(cfg):
    assert not evaluate(cfg, state(positions=[Position("XYZ", 80, "Industrials")], cash=420), idea(), TODAY).approved


def test_cash_floor(cfg):
    d = evaluate(cfg, state(cash=60), idea(entry=20, stop=18.8, target=24), TODAY)
    # 60 cash - 50 floor = 10 spendable -> 0 shares of a $20 stock
    assert not d.approved


def test_weekly_trade_cap(cfg):
    assert not evaluate(cfg, state(trades_last_7d=2), idea(), TODAY).approved


def test_batch_respects_limits_across_ideas(cfg):
    ideas = [idea(symbol=s, sector=f"Sec{s}", entry=20, stop=18.8, target=24, conviction=c)
             for s, c in (("A", 7), ("B", 9), ("C", 8))]
    ds = evaluate_batch(cfg, state(), ideas, TODAY)
    approved = [d.symbol for d in ds if d.approved]
    assert approved == ["B", "C"]  # best conviction first, weekly cap of 2


def test_trading_days():
    assert trading_days_between(date(2026, 12, 4), date(2026, 12, 7)) == 1  # Fri -> Mon
    assert trading_days_between(date(2026, 12, 7), date(2026, 12, 21)) == 10


def test_etf_skips_earnings_check(cfg):
    assert evaluate(cfg, state(), idea(asset_type="etf", next_earnings=None), TODAY).approved
    assert not evaluate(cfg, state(), idea(asset_type="stock", next_earnings=None), TODAY).approved
