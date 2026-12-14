# End-of-day report (weekdays, 4:17 PM Eastern)

Schedule: `CRON_TZ=America/New_York 17 16 * * 1-5`

Follow CLAUDE.md strictly. You are a runner here; no trading decisions. State is saved automatically to
`/mnt/project-files/day-trading-bot/live-state/`; do not commit state to git.

1. `pip install -r requirements.txt` if `python -c "import yaml, requests"` fails.
2. Run `python -m bot monitor` (records the day's fills, exits and closing equity; catches any exits since the close-out).
3. Run `python -m bot grade` (hindsight replay of today's trades, ideas and screen candidates ->
   `reviews/grades-<date>.md`). If it fails, note the error in the email and carry on.
4. Run `python -m bot report`. It prints the report (with a "Hindsight check" section) and saves it under `live-state/reports/`.
5. Learning: use the **journal-reviewer** subagent on today's `reviews/grades-<date>.md` and the lessons
   file (`python -m bot lessons --path`). It adds evidence to existing lessons or adds new `watching`
   lessons in that file, following its own instructions. Daily runs never promote, retire or
   rewrite lessons (the weekly review does), and never edit code, `config.yaml` or agent files.
6. Deliver the report by email with the Gmail connector to the address named in the scheduled task
   (subject "Day trading bot report <date>"), with a short "What the bot learned today" paragraph at
   the end (2-4 plain sentences from step 5). Only if email fails, open a GitHub issue instead.
