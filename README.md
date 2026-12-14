# Day trading bot

A long-only day trading bot for holds of 10 minutes to 48 hours, run by Claude Code scheduled tasks on
Alpaca. It is a copy of the swing trading bot (emanbball11/swing-trading-bot) with faster, riskier
settings and one new agent that watches news and big-money buys. Claude subagents find and critique
ideas; plain Python enforces every risk limit in `config.yaml` and is the only code that places orders.

**Status: paper trading, autonomous (`require_approval: false`).** Not financial advice. Expect losing
trades and losing days; the limits are there so no streak can do serious damage.

## How a day works (US Eastern, weekdays)

| Time | Task prompt | What happens |
| --- | --- | --- |
| 9:15 AM | `prompts/premarket-catalysts.md` | overnight headlines, insider buys, 13D/13G stakes and deals go into the day's catalyst scores and watchlist; regime checked |
| 9:40 AM to 3:20 PM, every 10 min | `prompts/market-session.md` | monitor, then the code screen. Only names not reviewed today go to the agents (scout, chart analyst, news analyst, skeptic; catalyst analyst hourly); a reviewed name returns after 60+ minutes if it makes a new high of day or reclaims VWAP, then the risk manager, then execute right away |
| every 5 min between scans, only while something is held | `prompts/market-session.md` | `monitor --if-active`: fills, 10-minute entry expiry, trailing stops, 48h time exit, daily stop, news exits |
| 3:45 PM | `prompts/closeout.md` | cancels unfilled entries, sells intraday trades, keeps only swing trades that are in profit or flat (max 2, max 50% of equity) |
| 4:17 PM | `prompts/end-of-day-report.md` | records exits and closing equity, emails the daily report |
| 4:17 PM (same run) | `prompts/end-of-day-report.md` | `bot grade` replays what each trade, rejected idea and screened name did next; new evidence goes into `lessons.md` |
| Sat 10 AM | `prompts/weekly-review.md` | grades the week's trades, rejected ideas and screens; promotes or retires lessons; lists proposals for Ethan |
| 1st Sat 11 AM | `prompts/monthly-review.md` | monthly stats, may open a PR proposing config changes (needs 30+ trades) |

Scheduled tasks normally run at most once an hour, so the market session is one task per hour
(9:38, 10:38 ... 2:38) that loops with `python -m bot tick`: a scan at each 10-minute mark and a
monitor-only pass at the 5-minute marks in between. Stops and take-profits rest at Alpaca as bracket
orders, so selling never waits for a scan.

**What it scans:** S&P 500 and Nasdaq-100 stocks (`data/universe.csv`), broad, sector, international and
gold ETFs (`data/etfs.csv`; bond and commodity funds dropped as too slow), plus up to 3 catalyst names a
day that pass the same filters. No leveraged or inverse funds, nothing under $5 or under $20M a day of
trading. Stocks above 40% of bot equity per share are fractional-only (intraday). Hard filters: up from today's open or above today's VWAP
(so intraday reversals on red days count), no more than 3% under the 20-day average, volume pace 1.2x normal
or more. Rank: the larger of today's % gain and % gain from the open + 3 x relative volume
- 2 x max(% above VWAP - 4, 0) + catalyst score; top 20 with 4 ETF seats.

**Data:** Alpaca's free plan gives real-time prices and quotes from IEX only, and SIP (all exchanges)
5-minute bars delayed about 15 minutes. The bot uses the live IEX price and quote for entries, the
spread check and trailing stops, and the delayed SIP bars for VWAP, opening range, 5-minute ATR/RSI and
relative volume. A paid real-time plan removes the lag: set `data.intraday_delay_minutes: 0`.

## Risk limits (see `config.yaml`)

3% max loss per trade (the hard ceiling), 40% max per position, 4 positions max (2 when SPY is below
its 200-day average, at half size), 50% per sector, 10% cash floor, 6 new trades a day, entries only
9:40 AM to 3:20 PM, bid-ask spread at most 0.2%, conviction 5+. Stops 1-3% (intraday) or 3-6% (swing),
reward/risk 2+. Legs at +2R and +3R (first leg +1.5R for intraday entries from 11:00 AM); stop to breakeven at +1R, then trails (2 x 5-min ATR intraday,
1.5 x daily ATR swing). Entries expire after 10 minutes. Intraday trades are out by 3:45 PM; swing
trades by 48 hours. Earnings inside the hold are rejected. Big-money trades are skipped if the price
already ran 5% since the headline. **Daily stop at -5%** (no new entries, intraday positions closed),
half size at 10% drawdown, **kill switch at 20% drawdown**, entries paused after an 8% 5-day loss.

Whole shares by default. When one share costs more than the position cap allows (e.g. META, NVDA),
`account.fractional.enabled` lets the bot buy a fraction of a share instead, for intraday trades only:
a plain day limit buy, then a day stop order at Alpaca once it fills (Alpaca has no bracket orders for
fractional shares), with the take-profit checked by the 5-minute monitor. If a stop can't be placed,
the position is sold.

Example at $500: risk budget $15. A $20 stock with a $19.60 stop risks $0.40 a share, so 37 shares by
risk, but the 40% cap allows 10 ($200). Max loss $4. With tight stops the position cap usually binds
first, so real risk per trade often lands between 0.8% and 1.5%.

## Setup

1. **Alpaca:** a separate paper account for this bot (not the swing bot's) with its own API keys.
2. **Cloud environment** (claude.ai/code, environment settings):
   - Network secret: hosts `paper-api.alpaca.markets` and `data.alpaca.markets`, custom headers
     `APCA-API-KEY-ID` = key id and `APCA-API-SECRET-KEY` = secret (no prefix).
   - Setup script: `pip install -r requirements.txt`
3. **Scheduled tasks:** one per row of the table above (the market session is one hourly task), each
   pointing at this repo and that prompt file. Each prompt file lists its cron line
   (with `CRON_TZ=America/New_York`). Turn them on only after a dry-run day.
4. Locally, keys can go in env vars `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY` instead.

## Budget and state
- `account.starting_capital: 500` makes the bot manage $500 plus its own gains and losses, whatever the
  brokerage balance is.
- State (journal, kill switch, daily stop, review cache, proposals, runs, reports, closing equity, a
  daily-bar cache) lives in the Claude project's shared folder `/mnt/project-files/day-trading-bot/live-state/`
  (override with `BOT_DATA_DIR`). It never touches the swing bot's `trading-bot/live-state/`, and its
  orders use the client id prefix `dtb-` (the swing bot's are `swb-`).

## Kill switches and going live
- `mode: halt` in `config.yaml` stops all new orders; exits keep being managed.
- The daily stop writes `state/daily_stop.json` for today only; it clears itself the next day.
- If the 20% kill switch trips, `halt.json` appears under `day-trading-bot/live-state/state/`. Delete it
  yourself to resume.
- Live trading needs `mode: live` **and** `BOT_ALLOW_LIVE=yes` in the environment, plus live keys, and
  approval mode (autonomous trading is refused live). Review after 2 weeks of paper results first.

## Development
`pip install -r requirements.txt -r requirements-dev.txt && python -m pytest -q`
