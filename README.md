# Swing trading bot

A long-only swing trading bot for weekly-to-monthly holds, run by Claude Code scheduled tasks on Alpaca.
Claude subagents find and critique ideas; plain Python enforces every risk limit in `config.yaml` and is
the only code that places orders. Every trade needs Ethan's approval (merging a pull request).

**Status: paper trading.** Not financial advice. Expect losing trades; the limits are there so no
streak can do serious damage.

## How a day works

| Time (Eastern) | Task prompt | What happens |
| --- | --- | --- |
| Weekdays, hourly 10 AM to 3 PM | `prompts/hourly-scan.md` | monitor, then the code screen of ~550 stocks and ETFs. Only names not reviewed in the last 5 days go to the agents (scout, chart analyst, news analyst, skeptic), then the risk manager. In autonomous mode, approved trades are placed right away |
| Weekdays 4:15 PM | `prompts/end-of-day-report.md` | records fills and exits, cancels unfilled entries, emails the daily report (bought, sold, won, lost, holding) |
| Weekdays 9:45 AM | `prompts/morning-execute.md` | only when `require_approval: true`: places trades from merged proposal PRs |
| Saturdays 10 AM | `prompts/weekly-review.md` | re-checks each open thesis |
| 1st Saturday 11 AM | `prompts/monthly-review.md` | grades closed trades, may open a PR proposing config changes |

**Autonomous vs approval:** `require_approval: false` (the current paper trial) lets the bot trade on its
own inside every limit below. The code refuses autonomous mode when `mode: live`, so approval must be
switched back on before real money.

**What it scans:** S&P 500 stocks (`data/universe.csv`) plus 49 stable ETFs (`data/etfs.csv`): broad
index, dividend, sector, international, bond, gold/silver and commodity funds. No leveraged or inverse
funds, no crypto, nothing under $10 or with under $20M a day of trading. 8 of the 30 screen seats are
reserved for ETFs. ETFs share the sector cap with stocks in the same sector.

## Risk limits (small-account defaults, see `config.yaml`)

1.5% max loss per trade, 30% max per position, 3 positions max (1 when SPY is below its 200-day
average), one position per sector, 10% cash floor, 2 new trades per week, stop 2x ATR (3% to 10%),
half sold at 2R, stop to breakeven at 2R then trails 3x ATR, 60-day max hold, half size at 8% drawdown,
**kill switch at 15% drawdown**, entries paused after a 4% weekly loss. Whole shares only.

Example at $500: risk budget $7.50. A $40 stock with a $36.80 stop risks $3.20/share, so 2 shares ($80).
One sells at $46.40 (2R); the other rides with a trailing stop toward $52.80 (4R).

## Setup

1. **Alpaca:** create an account at alpaca.markets, open the Paper Trading dashboard, generate paper API keys.
2. **Cloud environment** (claude.ai/code, environment settings):
   - Network secret: hosts `paper-api.alpaca.markets` and `data.alpaca.markets`, custom headers
     `APCA-API-KEY-ID` = key id and `APCA-API-SECRET-KEY` = secret (no prefix).
   - Setup script: `pip install -r requirements.txt`
3. **Scheduled tasks:** one per row of the table above, each pointing at this repo and that prompt file.
   Each prompt file lists its cron line (with `CRON_TZ=America/New_York`).
4. Locally, keys can go in env vars `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY` instead.

## Budget and state
- `account.starting_capital: 500` makes the bot manage $500 plus its own gains and losses, whatever the
  brokerage balance is.
- State that must survive between runs (journal, kill switch, review cache, proposals, reports, closing
  equity) lives in the Claude project's shared folder `/mnt/project-files/trading-bot/live-state/`
  (override with `BOT_DATA_DIR`).

## Kill switch and going live
- `mode: halt` in `config.yaml` stops all new orders; exits keep being managed.
- If the 15% kill switch trips, `halt.json` appears in the project's shared files under
  `trading-bot/live-state/state/`. Delete it yourself to resume.
- Live trading needs `mode: live` **and** `BOT_ALLOW_LIVE=yes` in the environment, plus live keys.
  Don't do this before at least 12 weeks and 30 closed paper trades.

## Development
`pip install -r requirements.txt -r requirements-dev.txt && python -m pytest -q`
