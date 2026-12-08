"""The risk manager. Pure functions: no network, fully unit-tested.

Claude proposes ideas; this module alone decides whether an idea is allowed
and how many shares it gets. Anything it rejects never reaches the broker.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta


@dataclass
class Position:
    symbol: str
    market_value: float
    sector: str


@dataclass
class AccountState:
    equity: float
    cash: float
    positions: list[Position]
    peak_equity: float
    equity_5d_ago: float
    trades_last_7d: int
    regime_bull: bool
    halted_reason: str | None = None      # from state/halt.json (kill switch tripped)
    pending_cost: float = 0.0              # open, unfilled entry orders


@dataclass
class Idea:
    symbol: str
    sector: str
    entry: float              # limit price
    stop: float
    conviction: int           # skeptic's score, 0-10
    skeptic_veto: bool
    next_earnings: str | None  # ISO date or None if unknown
    thesis: str = ""
    target: float | None = None  # optional; first target is computed from R if absent
    asset_type: str = "stock"     # "stock" or "etf"; ETFs have no earnings reports


@dataclass
class Leg:
    qty: int
    take_profit: float


@dataclass
class Decision:
    symbol: str
    approved: bool
    reasons: list[str] = field(default_factory=list)
    qty: int = 0
    entry: float = 0.0
    stop: float = 0.0
    risk_per_share: float = 0.0
    risk_dollars: float = 0.0
    cost: float = 0.0
    legs: list[Leg] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def trading_days_between(start: date, end: date) -> int:
    """Weekdays after start up to and including end (ignores holidays, so slightly conservative)."""
    if end <= start:
        return 0
    days, d = 0, start
    while d < end:
        d += timedelta(days=1)
        if d.weekday() < 5:
            days += 1
    return days


def portfolio_gates(cfg: dict, st: AccountState) -> list[str]:
    """Reasons no new trade may open today, regardless of the idea."""
    cb, acct = cfg["circuit_breakers"], cfg["account"]
    out = []
    if cfg["mode"] == "halt":
        out.append("config mode is halt")
    if st.halted_reason:
        out.append(f"kill switch is set: {st.halted_reason}")
    dd = drawdown_pct(st)
    if dd >= cb["drawdown_kill_switch_pct"]:
        out.append(f"drawdown {dd:.1f}% >= kill switch {cb['drawdown_kill_switch_pct']}%")
    if st.equity_5d_ago > 0:
        wk = 100 * (st.equity / st.equity_5d_ago - 1)
        if wk <= -cb["weekly_loss_pause_pct"]:
            out.append(f"down {abs(wk):.1f}% this week >= pause {cb['weekly_loss_pause_pct']}%")
    if len(st.positions) >= max_positions(cfg, st):
        out.append(f"{len(st.positions)} positions open, max is {max_positions(cfg, st)}")
    if st.trades_last_7d >= acct["max_new_trades_per_week"]:
        out.append(f"{st.trades_last_7d} trades in the last 7 days, max is {acct['max_new_trades_per_week']}")
    return out


def drawdown_pct(st: AccountState) -> float:
    peak = max(st.peak_equity, st.equity)
    return 0.0 if peak <= 0 else 100 * (1 - st.equity / peak)


def max_positions(cfg: dict, st: AccountState) -> int:
    n = cfg["account"]["max_open_positions"]
    if not st.regime_bull:
        n = min(n, cfg["circuit_breakers"]["bear_max_positions"])
    return n


def size_multiplier(cfg: dict, st: AccountState) -> tuple[float, list[str]]:
    m, notes = 1.0, []
    if drawdown_pct(st) >= cfg["circuit_breakers"]["drawdown_halve_size_pct"]:
        m *= 0.5
        notes.append("half size: account is in drawdown")
    if not st.regime_bull:
        m *= cfg["circuit_breakers"]["bear_size_multiplier"]
        notes.append("reduced size: market below its 200-day average")
    return m, notes


def evaluate(cfg: dict, st: AccountState, idea: Idea, today: date | None = None) -> Decision:
    today = today or date.today()
    acct, ex, en = cfg["account"], cfg["exits"], cfg["entry"]
    d = Decision(symbol=idea.symbol, approved=False, entry=round(idea.entry, 2), stop=round(idea.stop, 2))
    r = d.reasons

    r.extend(portfolio_gates(cfg, st))
    if any(p.symbol == idea.symbol for p in st.positions):
        r.append("already holding this symbol")

    # --- the idea itself
    if idea.entry < en["min_price"]:
        r.append(f"price {idea.entry} below minimum {en['min_price']}")
    risk_ps = idea.entry - idea.stop
    if risk_ps <= 0:
        r.append("stop must be below entry")
        return d
    stop_pct = 100 * risk_ps / idea.entry
    if stop_pct > ex["max_stop_pct"]:
        r.append(f"stop is {stop_pct:.1f}% away, max is {ex['max_stop_pct']}%")
    if stop_pct < ex["min_stop_pct"]:
        r.append(f"stop is {stop_pct:.1f}% away, min is {ex['min_stop_pct']}% (too tight for a swing trade)")
    first_tp = idea.entry + ex["first_target_r"] * risk_ps
    if idea.target is not None:
        rr = (idea.target - idea.entry) / risk_ps
        if rr < en["min_reward_risk"]:
            r.append(f"reward/risk {rr:.2f} below {en['min_reward_risk']}")
    if idea.skeptic_veto:
        r.append("skeptic vetoed")
    if idea.conviction < en["min_conviction"]:
        r.append(f"conviction {idea.conviction} below {en['min_conviction']}")
    if idea.asset_type == "etf":
        pass
    elif not idea.next_earnings:
        r.append("next earnings date unknown")
    else:
        try:
            ed = date.fromisoformat(idea.next_earnings)
            if ed >= today and trading_days_between(today, ed) <= en["earnings_blackout_days"]:
                r.append(f"earnings on {ed} is within {en['earnings_blackout_days']} trading days")
        except ValueError:
            r.append(f"bad earnings date {idea.next_earnings!r}")

    # --- sizing
    mult, d.notes = size_multiplier(cfg, st)
    risk_budget = st.equity * acct["risk_per_trade_pct"] / 100 * mult
    qty_risk = math.floor(risk_budget / risk_ps)
    qty_cap = math.floor(st.equity * acct["max_position_pct"] / 100 * mult / idea.entry)
    spendable = st.cash - st.pending_cost - st.equity * acct["min_cash_pct"] / 100
    qty_cash = math.floor(max(spendable, 0) / idea.entry)
    sector_now = sum(p.market_value for p in st.positions if p.sector == idea.sector)
    sector_room = st.equity * acct["max_sector_pct"] / 100 - sector_now
    qty_sector = math.floor(max(sector_room, 0) / idea.entry)
    qty = min(qty_risk, qty_cap, qty_cash, qty_sector)
    if qty < 1:
        limits = {"risk budget": qty_risk, "position cap": qty_cap, "cash floor": qty_cash, "sector cap": qty_sector}
        tight = min(limits, key=limits.get)
        r.append(f"position rounds to 0 shares (limited by {tight}); stock too expensive for this account size")

    if r:
        return d

    d.approved = True
    d.qty = qty
    d.risk_per_share = round(risk_ps, 2)
    d.risk_dollars = round(qty * risk_ps, 2)
    d.cost = round(qty * idea.entry, 2)
    if qty >= 2:
        first = math.ceil(qty / 2)
        d.legs = [Leg(first, round(first_tp, 2)),
                  Leg(qty - first, round(idea.entry + ex["runner_target_r"] * risk_ps, 2))]
    else:
        d.legs = [Leg(qty, round(first_tp, 2))]
    return d


def evaluate_batch(cfg: dict, st: AccountState, ideas: list[Idea], today: date | None = None) -> list[Decision]:
    """Evaluate ideas best-conviction first, updating the state as each one is approved."""
    out = []
    for idea in sorted(ideas, key=lambda i: -i.conviction):
        dec = evaluate(cfg, st, idea, today)
        out.append(dec)
        if dec.approved:
            st.positions = st.positions + [Position(idea.symbol, dec.cost, idea.sector)]
            st.pending_cost += dec.cost
            st.trades_last_7d += 1
    return out
