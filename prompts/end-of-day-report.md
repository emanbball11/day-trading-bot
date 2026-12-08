# End-of-day report (weekdays, 4:17 PM Eastern)

Schedule: `CRON_TZ=America/New_York 17 16 * * 1-5`

Follow CLAUDE.md strictly. You are a runner here; no trading decisions. State is saved automatically to
`/mnt/project-files/day-trading-bot/live-state/`; do not commit state to git.

1. `pip install -r requirements.txt` if `python -c "import yaml, requests"` fails.
2. Run `python -m bot monitor` (records the day's fills, exits and closing equity; catches any exits since the close-out).
3. Run `python -m bot report`. It prints the report and saves it under `live-state/reports/`.
4. Deliver it by email with the Gmail connector to the address named in the scheduled task
   (subject "Day trading bot report <date>"). Only if email fails, open a GitHub issue instead.
