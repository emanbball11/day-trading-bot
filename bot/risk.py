"""The risk manager. Pure functions: no network, fully unit-tested.

Claude proposes ideas; this module alone decides whether an idea is allowed
and how many shares it gets. Anything it rejects never reaches the broker.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from .config import parse_hhmm

STYLES = ("intraday", "swing")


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
    trades_today: int
    regime_bull: bool
    equity_day_open: float = 0.0           # bot equity at the last close; 0 = unknown
    halted_reason: str | None = None       # from state/halt.json (kill switch tripped)
    daily_stop_reason: str | None = None   # from state/daily_stop.json, set by the monitor today
    pending_cost: float = 0.0              # open, unfilled entry orders
    clock: time | None = None              # current US Eastern time; None skips the entry window (tests, dry runs)
    spy_weak_today: bool = False           # SPY down 1%+ and below VWAP: no new intraday entries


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
    style: str = "intraday"       # "intraday" (out by 3:45 PM) or "swing" (up to 48 hours)
    spread_pct: float | None = None       # bid-ask spread as % of price, filled in by code from a live quote
    catalyst: str | None = None           # e.g. "insider_buy", "13d", "deal"; None = no big-money catalyst
    catalyst_run_pct: float | None = None  # % move since the catalyst headline, measured by code
    fractionable: bool = False            # Alpaca allows fractional shares of it (filled in by code)


@dataclass
class Leg:
    qty: float
    take_profit: float


@dataclass
class Decision:
    symbol: str
    approved: bool
    reasons: list[str] = field(default_factory=list)
    qty: float = 0
    fractional: bool = False      # sized in fractional shares: plain limit buy + day stop, no bracket
    target: float = 0.0           # fractional trades: take-profit the monitor checks every 5 minutes
    entry: float = 0.0
    stop: float = 0.0
    style: str = "intraday"
    risk_per_share: float = 0.0
    risk_dollars: float = 0.0
    cost: float = 0.0
    legs: list[Leg] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def add_trading_days(start: date, n: int) -> date:
    d = start
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def planned_exit_date(style: str, today: date) -> date:
    """Last day the trade can still be open: today for intraday, two trading days later for swing (48h)."""
    return today if style == "intraday" else add_trading_days(today, 2)


def daily_loss_pct(st: AccountState) -> float:
    if st.equity_day_open <= 0:
        return 0.0
    return 100 * (1 - st.equity / st.equity_day_open)


def portfolio_gates(cfg: dict, st: AccountState) -> list[str]:
    """Reasons no new trade may open right now, regardless of the idea."""
    cb, acct, en = cfg["circuit_breakers"], cfg["account"], cfg["entry"]
    out = []
    if cfg["mode"] == "halt":
        out.append("config mode is halt")
    if st.halted_reason:
        out.append(f"kill switch is set: {st.halted_reason}")
    if st.daily_stop_reason:
        out.append(f"daily stop is set: {st.daily_stop_reason}")
    dd = drawdown_pct(st)
    if dd >= cb["drawdown_kill_switch_pct"]:
        out.append(f"drawdown {dd:.1f}% >= kill switch {cb['drawdown_kill_switch_pct']}%")
    dl = daily_loss_pct(st)
    if dl >= cb["daily_loss_stop_pct"]:
        out.append(f"down {dl:.1f}% today >= daily stop {cb['daily_loss_stop_pct']}%")
    if st.equity_5d_ago > 0:
        wk = 100 * (st.equity / st.equity_5d_ago - 1)
        if wk <= -cb["five_day_loss_pause_pct"]:
            out.append(f"down {abs(wk):.1f}% over 5 days >= pause {cb['five_day_loss_pause_pct']}%")
    if len(st.positions) >= max_positions(cfg, st):
        out.append(f"{len(st.positions)} positions open, max is {max_positions(cfg, st)}")
    if st.trades_today >= acct["max_new_trades_per_day"]:
        out.append(f"{st.trades_today} trades today, max is {acct['max_new_trades_per_day']}")
    if st.clock is not None:
        start, end = parse_hhmm(en["window_start"]), parse_hhmm(en["window_end"])
        if not (start <= st.clock < end):
            out.append(f"outside the entry window {en['window_start']} to {en['window_end']} ET")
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


def first_target_r(cfg: dict, style: str, at: time | None) -> float:
    """First take-profit in R. Intraday entries after exits.late_target_after (11:00 ET) use the nearer
    exits.late_first_target_r: hindsight grades showed far targets rarely get hit after mid-morning."""
    ex = cfg["exits"]
    late_r, after = ex.get("late_first_target_r"), ex.get("late_target_after")
    if style == "intraday" and late_r and after and at is not None and at >= parse_hhmm(after):
        return float(late_r)
    return float(ex["first_target_r"])


def evaluate(cfg: dict, st: AccountState, idea: Idea, today: date | None = None,
             at: time | None = None) -> Decision:
    """at = time of day (US Eastern) the entry would be placed; picks the first target (see first_target_r)."""
    today = today or date.today()
    acct, ex, en = cfg["account"], cfg["exits"], cfg["entry"]
    d = Decision(symbol=idea.symbol, approved=False, entry=round(idea.entry, 2), stop=round(idea.stop, 2),
                 style=idea.style)
    r = d.reasons

    r.extend(portfolio_gates(cfg, st))
    if any(p.symbol == idea.symbol for p in st.positions):
        r.append("already holding this symbol")
    if idea.style not in STYLES:
        r.append(f"style must be intraday or swing, got {idea.style!r}")
        return d
    band = ex[idea.style]

    # --- the idea itself
    if idea.entry < en["min_price"]:
        r.append(f"price {idea.entry} below minimum {en['min_price']}")
    risk_ps = idea.entry - idea.stop
    if risk_ps <= 0:
        r.append("stop must be below entry")
        return d
    stop_pct = 100 * risk_ps / idea.entry
    if stop_pct > band["max_stop_pct"] + 1e-9:
        r.append(f"stop is {stop_pct:.2f}% away, max for {idea.style} is {band['max_stop_pct']}%")
    if stop_pct < band["min_stop_pct"] - 1e-9:
        r.append(f"stop is {stop_pct:.2f}% away, min for {idea.style} is {band['min_stop_pct']}%")
    tp_r = first_target_r(cfg, idea.style, at)
    first_tp = idea.entry + tp_r * risk_ps
    if idea.target is not None:
        rr = (idea.target - idea.entry) / risk_ps
        if rr < en["min_reward_risk"] - 1e-9:
            r.append(f"reward/risk {rr:.2f} below {en['min_reward_risk']}")
    if idea.skeptic_veto:
        r.append("skeptic vetoed")
    if idea.conviction < en["min_conviction"]:
        r.append(f"conviction {idea.conviction} below {en['min_conviction']}")
    if idea.spread_pct is None:
        r.append("bid-ask spread unknown (no two-sided quote)")
    elif idea.spread_pct > en["max_spread_pct"]:
        r.append(f"bid-ask spread {idea.spread_pct:.2f}% above {en['max_spread_pct']}%")
    if idea.style == "intraday" and st.spy_weak_today:
        r.append("SPY is down on the day and below VWAP: no new intraday entries")
    if idea.catalyst:
        if idea.catalyst_run_pct is None:
            r.append("catalyst trade but the move since the headline is unknown")
        elif idea.catalyst_run_pct >= en["catalyst_max_run_pct"]:
            r.append(f"already up {idea.catalyst_run_pct:.1f}% since the catalyst, max {en['catalyst_max_run_pct']}%")
    if idea.asset_type == "etf":
        pass
    elif not idea.next_earnings:
        r.append("next earnings date unknown")
    else:
        try:
            ed = date.fromisoformat(idea.next_earnings)
            exit_by = planned_exit_date(idea.style, today)
            if today <= ed <= exit_by:
                r.append(f"earnings on {ed} falls inside the hold (planned exit by {exit_by})")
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
    frac_qty = 0.0
    if qty < 1:
        # Fractional shares only when one whole share is more than the position cap allows, the trade is
        # intraday (closed by 3:45 PM, so a day-only stop always covers it), and Alpaca allows it.
        fr = cfg["account"].get("fractional") or {}
        raw = min(risk_budget / risk_ps, st.equity * acct["max_position_pct"] / 100 * mult / idea.entry,
                  max(spendable, 0) / idea.entry, max(sector_room, 0) / idea.entry)
        frac_qty = math.floor(raw * 1000) / 1000
        if not fr.get("enabled"):
            frac_qty = 0.0
        elif idea.style != "intraday":
            r.append("fractional shares are for intraday trades only")
            frac_qty = 0.0
        elif not idea.fractionable:
            r.append("Alpaca does not allow fractional shares of this symbol")
            frac_qty = 0.0
        elif frac_qty * idea.entry < fr.get("min_cost", 10):
            r.append(f"fractional position ${frac_qty * idea.entry:.2f} is below the ${fr.get('min_cost', 10)} minimum")
            frac_qty = 0.0
        if not frac_qty:
            limits = {"risk budget": qty_risk, "position cap": qty_cap, "cash floor": qty_cash, "sector cap": qty_sector}
            tight = min(limits, key=limits.get)
            r.append(f"position rounds to 0 shares (limited by {tight})")

    if r:
        return d

    if frac_qty:
        d.approved, d.fractional, d.qty = True, True, frac_qty
        d.risk_per_share = round(risk_ps, 2)
        d.risk_dollars = round(frac_qty * risk_ps, 2)
        d.cost = round(frac_qty * idea.entry, 2)
        d.target = round(first_tp, 2)
        d.legs = [Leg(frac_qty, round(first_tp, 2))]
        d.notes.append("fractional shares: stop rests at Alpaca as a day order, target checked every 5 minutes")
        if tp_r != ex["first_target_r"]:
            d.notes.append(f"entry after {ex['late_target_after']} ET: target at +{tp_r:g}R instead of +{ex['first_target_r']:g}R")
        return d

    if tp_r != ex["first_target_r"]:
        d.notes.append(f"entry after {ex['late_target_after']} ET: first target at +{tp_r:g}R instead of +{ex['first_target_r']:g}R")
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


def evaluate_batch(cfg: dict, st: AccountState, ideas: list[Idea], today: date | None = None,
                   at: time | None = None) -> list[Decision]:
    """Evaluate ideas best-conviction first, updating the state as each one is approved."""
    out = []
    for idea in sorted(ideas, key=lambda i: -i.conviction):
        dec = evaluate(cfg, st, idea, today, at)
        out.append(dec)
        if dec.approved:
            st.positions = st.positions + [Position(idea.symbol, dec.cost, idea.sector)]
            st.pending_cost += dec.cost
            st.trades_today += 1
    return out


def overnight_keepers(cfg: dict, equity: float, holdings: list[dict]) -> set[str]:
    """Which positions may stay open past the close-out.

    holdings: [{"symbol", "style", "market_value", "unrealized_pl"}]. Only swing-tagged positions
    that are in profit or flat qualify, best first, up to overnight.max_positions and
    overnight.max_pct_of_equity of bot equity.
    """
    on = cfg["overnight"]
    room = equity * on["max_pct_of_equity"] / 100
    keep: set[str] = set()
    used = 0.0
    swing = [h for h in holdings if h.get("style") == "swing" and h["unrealized_pl"] >= 0]
    for h in sorted(swing, key=lambda h: -h["unrealized_pl"] / max(h["market_value"], 1e-9)):
        if len(keep) >= on["max_positions"] or used + h["market_value"] > room + 1e-9:
            continue
        keep.add(h["symbol"])
        used += h["market_value"]
    return keep


def trailing_stop(cfg: dict, style: str, cur_stop: float, fill: float, risk_ps: float, high_since_fill: float,
                  last_price: float, atr5: float | None, atr_daily: float | None, last_close: float) -> float:
    """New stop: breakeven once the high reaches +breakeven_after_r R, then trail by style.

    Never lower than the current stop, never above 99% of the live price.
    """
    ex = cfg["exits"]
    new = cur_stop
    if risk_ps > 0 and high_since_fill >= fill + ex["breakeven_after_r"] * risk_ps:
        new = max(new, fill)
        mult = ex[style]["trail_atr_multiple"]
        if style == "intraday" and atr5:
            new = max(new, last_price - mult * atr5)
        elif style == "swing" and atr_daily:
            new = max(new, last_close - mult * atr_daily)
    new = round(min(new, last_price * 0.99), 2)  # never place a stop at or above the live price
    return new if new > cur_stop else cur_stop


def clock_of(dt: datetime) -> time:
    return time(dt.hour, dt.minute)
