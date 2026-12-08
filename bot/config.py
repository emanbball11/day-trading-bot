"""Load and sanity-check config.yaml. Every limit the bot obeys comes from here."""
from __future__ import annotations

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

REQUIRED = {
    "account": ["risk_per_trade_pct", "max_position_pct", "max_open_positions",
                "max_sector_pct", "min_cash_pct", "max_new_trades_per_week"],
    "exits": ["stop_atr_multiple", "max_stop_pct", "min_stop_pct", "first_target_r",
              "runner_target_r", "breakeven_after_r", "trail_atr_multiple",
              "review_after_days", "max_hold_days"],
    "circuit_breakers": ["drawdown_halve_size_pct", "drawdown_kill_switch_pct",
                         "weekly_loss_pause_pct", "regime_symbol", "regime_sma_days",
                         "bear_max_positions", "bear_size_multiplier"],
    "entry": ["min_price", "min_avg_dollar_volume", "min_reward_risk",
              "earnings_blackout_days", "min_conviction", "max_chase_pct", "max_candidates"],
}

# Hard ceilings that no config edit can exceed. A typo like risk 15 instead of 1.5
# should stop the bot, not bet the account.
CEILINGS = {
    ("account", "risk_per_trade_pct"): 3.0,
    ("account", "max_position_pct"): 50,
    ("account", "max_open_positions"): 10,
    ("exits", "max_stop_pct"): 20,
    ("circuit_breakers", "drawdown_kill_switch_pct"): 30,
}


class ConfigError(ValueError):
    pass


def load(path: str | os.PathLike | None = None) -> dict:
    path = Path(path or os.environ.get("BOT_CONFIG", ROOT / "config.yaml"))
    with open(path) as f:
        cfg = yaml.safe_load(f)
    validate(cfg)
    return cfg


def validate(cfg: dict) -> None:
    if cfg.get("mode") not in ("paper", "live", "halt"):
        raise ConfigError("mode must be paper, live or halt")
    for section, keys in REQUIRED.items():
        if section not in cfg:
            raise ConfigError(f"missing section: {section}")
        for k in keys:
            if k not in cfg[section]:
                raise ConfigError(f"missing {section}.{k}")
    for (section, key), ceiling in CEILINGS.items():
        if float(cfg[section][key]) > ceiling:
            raise ConfigError(f"{section}.{key}={cfg[section][key]} exceeds hard ceiling {ceiling}")
    allowed = cfg.get("allowed", {})
    for k in ("margin", "shorting", "options", "leveraged_etfs"):
        if allowed.get(k):
            raise ConfigError(f"allowed.{k} is not supported by this code yet")
    if cfg.get("require_approval") is False and cfg["mode"] == "live":
        raise ConfigError("autonomous trading (require_approval: false) is only allowed in paper mode")
    if not isinstance(cfg.get("require_approval"), bool):
        raise ConfigError("require_approval must be true or false")
    e = cfg["exits"]
    if e["min_stop_pct"] >= e["max_stop_pct"]:
        raise ConfigError("exits.min_stop_pct must be below max_stop_pct")
