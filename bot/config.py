"""Load and sanity-check config.yaml. Every limit the bot obeys comes from here."""
from __future__ import annotations

import os
from datetime import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

REQUIRED = {
    "account": ["risk_per_trade_pct", "max_position_pct", "max_open_positions",
                "max_sector_pct", "min_cash_pct", "max_new_trades_per_day"],
    "exits": ["intraday", "swing", "first_target_r", "runner_target_r", "breakeven_after_r",
              "review_after_hours", "closeout_time"],
    "overnight": ["max_positions", "max_pct_of_equity"],
    "circuit_breakers": ["drawdown_halve_size_pct", "drawdown_kill_switch_pct", "daily_loss_stop_pct",
                         "five_day_loss_pause_pct", "regime_symbol", "regime_sma_days",
                         "bear_max_positions", "bear_size_multiplier", "weak_day_spy_drop_pct"],
    "entry": ["min_price", "min_avg_dollar_volume", "min_relative_volume", "min_reward_risk",
              "min_conviction", "max_chase_pct", "max_spread_pct", "proposal_ttl_minutes",
              "entry_order_ttl_minutes", "window_start", "window_end", "max_candidates",
              "catalyst_max_run_pct"],
}
STYLE_KEYS = ["stop_atr_multiple", "min_stop_pct", "max_stop_pct", "trail_atr_multiple"]

# Hard ceilings that no config edit can exceed. A typo like risk 15 instead of 1.5
# should stop the bot, not bet the account.
CEILINGS = {
    ("account", "risk_per_trade_pct"): 3.0,
    ("account", "max_position_pct"): 50,
    ("account", "max_open_positions"): 10,
    ("circuit_breakers", "drawdown_kill_switch_pct"): 30,
    ("circuit_breakers", "daily_loss_stop_pct"): 10,
    ("account", "max_new_trades_per_day"): 20,
}
MAX_STOP_PCT_CEILING = 20  # stop width, either style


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
    for style in ("intraday", "swing"):
        e = cfg["exits"][style]
        for k in STYLE_KEYS:
            if k not in e:
                raise ConfigError(f"missing exits.{style}.{k}")
        if e["min_stop_pct"] >= e["max_stop_pct"]:
            raise ConfigError(f"exits.{style}.min_stop_pct must be below max_stop_pct")
        if e["max_stop_pct"] > MAX_STOP_PCT_CEILING:
            raise ConfigError(f"exits.{style}.max_stop_pct exceeds hard ceiling {MAX_STOP_PCT_CEILING}")
    if "max_hold_hours" not in cfg["exits"]["swing"] or float(cfg["exits"]["swing"]["max_hold_hours"]) > 48:
        raise ConfigError("exits.swing.max_hold_hours must be set and at most 48")
    en = cfg["entry"]
    if en.get("up_rule", "prior_close") not in ("prior_close", "open_or_vwap"):
        raise ConfigError("entry.up_rule must be prior_close or open_or_vwap")
    if not 0 <= float(en.get("max_below_sma20_pct", 0)) <= 10:
        raise ConfigError("entry.max_below_sma20_pct must be between 0 and 10")
    if int(en["min_conviction"]) < 5:
        raise ConfigError("entry.min_conviction below hard floor 5")
    if parse_hhmm(en["window_start"]) >= parse_hhmm(en["window_end"]):
        raise ConfigError("entry.window_start must be before window_end")
    if parse_hhmm(en["window_end"]) >= parse_hhmm(cfg["exits"]["closeout_time"]):
        raise ConfigError("entry.window_end must be before exits.closeout_time")


def parse_hhmm(s: str) -> time:
    try:
        h, m = str(s).split(":")
        return time(int(h), int(m))
    except Exception as e:  # noqa: BLE001
        raise ConfigError(f"bad time {s!r}, expected HH:MM") from e
