# Close-out (weekdays, 3:45 PM Eastern)

Schedule: `CRON_TZ=America/New_York 45 15 * * 1-5`

Follow CLAUDE.md strictly. You are only a runner here: no analysis, no judgment calls about trades.

1. `pip install -r requirements.txt` if `python -c "import yaml, requests"` fails.
2. Run `python -m bot monitor` (records fills and exits first).
3. Run `python -m bot closeout`. It cancels unfilled entries, sells intraday positions, and keeps only
   swing positions that are in profit or flat (at most 2, at most 50% of bot equity).
4. If either command errored, open a GitHub issue "Bot alert <date>: close-out failed" with the output.
5. Finish with one line per position sold or kept.
