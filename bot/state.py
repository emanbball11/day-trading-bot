"""Build the risk engine's AccountState from the broker, the journal and the halt file."""
from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone

from . import journal
from .alpaca import Alpaca
from .config import ROOT
from .paths import DATA
from .indicators import sma
from .risk import AccountState, Position

CLIENT_PREFIX = "swb-"


def universe(cfg: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for path in cfg["data"]["universe_files"]:
        with open(ROOT / path) as f:
            for r in csv.DictReader(f):
                out.setdefault(r["symbol"], r)
    return out


def regime(cfg: dict, api: Alpaca) -> dict:
    cb = cfg["circuit_breakers"]
    sym = cb["regime_symbol"]
    bars = api.daily_bars([sym], days=int(cb["regime_sma_days"] * 1.6))[sym]
    closes = [b["c"] for b in bars]
    avg = sma(closes, cb["regime_sma_days"])
    bull = avg is not None and closes[-1] > avg
    return {"symbol": sym, "close": round(closes[-1], 2), "sma": round(avg, 2) if avg else None,
            "bull": bull, "max_positions": cfg["account"]["max_open_positions"] if bull else cb["bear_max_positions"]}


def equity_history(api: Alpaca) -> tuple[float, float]:
    """(peak equity over the last year, equity 5 trading days ago)."""
    hist = api.portfolio_history("1A", "1D")
    eq = [e for e in (hist.get("equity") or []) if e]
    if not eq:
        return 0.0, 0.0
    return max(eq), (eq[-6] if len(eq) >= 6 else eq[0])


EQUITY_LOG = DATA / "state" / "equity_history.json"


def _equity_log() -> dict[str, float]:
    return json.loads(EQUITY_LOG.read_text()) if EQUITY_LOG.exists() else {}


def record_equity(day: str, equity: float) -> None:
    log = _equity_log()
    log[day] = round(equity, 2)
    EQUITY_LOG.parent.mkdir(parents=True, exist_ok=True)
    EQUITY_LOG.write_text(json.dumps(dict(sorted(log.items())), indent=2) + "\n")


def budget(cfg: dict, api: Alpaca, acct: dict | None = None, positions: list[dict] | None = None) -> dict:
    """The money the bot may manage.

    With account.starting_capital set, the bot ignores the rest of the brokerage balance and
    manages starting_capital plus everything it has made or lost since. Otherwise it uses
    the real account.
    """
    acct = acct or api.account()
    positions = positions if positions is not None else api.positions()
    real_equity, real_cash = float(acct["equity"]), float(acct["cash"])
    cap = cfg["account"].get("starting_capital")
    if not cap:
        peak, eq5 = equity_history(api)
        return {"equity": real_equity, "cash": real_cash, "peak": max(peak, real_equity),
                "equity_5d_ago": eq5, "real_equity": real_equity, "virtual": False}
    realized = sum(r.get("pnl", 0) for r in journal.read() if r["event"] == "exited")
    unrealized = sum(float(p["unrealized_pl"]) for p in positions)
    cost_basis = sum(float(p["cost_basis"]) for p in positions)
    equity = min(cap + realized + unrealized, real_equity)
    cash = min(cap + realized - cost_basis, real_cash)
    log = _equity_log()
    vals = list(log.values())
    return {"equity": round(equity, 2), "cash": round(cash, 2),
            "peak": max(vals + [equity, float(cap)]),
            "equity_5d_ago": vals[-5] if len(vals) >= 5 else float(cap),
            "real_equity": real_equity, "virtual": True}


def build(cfg: dict, api: Alpaca, regime_info: dict | None = None) -> AccountState:
    acct = api.account()
    uni = universe(cfg)
    positions = [Position(p["symbol"], abs(float(p["market_value"])), uni.get(p["symbol"], {}).get("sector", "Unknown"))
                 for p in api.positions()]
    held = {p.symbol for p in positions}

    # Unfilled bot entry orders count as positions and reserve cash.
    pending_cost = 0.0
    for o in api.orders("open"):
        if (o.get("client_order_id") or "").startswith(CLIENT_PREFIX) and o["side"] == "buy" \
                and float(o.get("filled_qty") or 0) == 0:
            cost = float(o["qty"]) * float(o["limit_price"])
            pending_cost += cost
            if o["symbol"] not in held:
                positions.append(Position(o["symbol"], cost, uni.get(o["symbol"], {}).get("sector", "Unknown")))
                held.add(o["symbol"])

    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    recent = [o for o in api.orders("all", after=week_ago)
              if (o.get("client_order_id") or "").startswith(CLIENT_PREFIX) and o["side"] == "buy"]
    trades_7d = len({o["client_order_id"].rsplit("-", 1)[0] for o in recent})  # legs of one trade count once

    b = budget(cfg, api, acct)
    regime_info = regime_info or regime(cfg, api)
    return AccountState(
        equity=b["equity"], cash=b["cash"], positions=positions,
        peak_equity=b["peak"], equity_5d_ago=b["equity_5d_ago"], trades_last_7d=trades_7d,
        regime_bull=regime_info["bull"], halted_reason=journal.halted(), pending_cost=pending_cost,
    )
