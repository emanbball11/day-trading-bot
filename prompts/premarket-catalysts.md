# Pre-market catalyst scan (weekdays, 9:15 AM Eastern)

Schedule: `CRON_TZ=America/New_York 15 9 * * 1-5`

Follow CLAUDE.md strictly. State lives in `/mnt/project-files/day-trading-bot/live-state/` (`<data>` below).
Do not commit state to git. No orders are placed in this run.

1. `pip install -r requirements.txt` if `python -c "import yaml, requests"` fails.
2. Run `python -m bot status` (regime, kill switch, daily stop). If it errors, open a GitHub issue
   "Bot alert <date>: pre-market status failed" with the error and stop.
3. Run `python -m bot catalysts --hours 18` (overnight headlines, filings and deals).
4. Use the **catalyst-analyst** subagent on the file it printed. It writes
   `<data>/runs/<date>/catalyst-scores.json`, which the day's scans use for ranking and the watchlist.
5. Finish with a short summary: regime, top catalysts and any names added to the watchlist.
