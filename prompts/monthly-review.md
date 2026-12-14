# Monthly review (first Saturday of the month, 11 AM Eastern)

Schedule: `CRON_TZ=America/New_York 47 10 * * 6` (every Saturday; cron can't say "first Saturday")

If today's day of the month is after the 7th, stop: this is not the first Saturday.

Follow CLAUDE.md strictly. State lives in `/mnt/project-files/day-trading-bot/live-state/` (journal,
reports, reviews, lessons.md).

Run `python -m bot grade --rollup` and `python -m bot stats`, then use the **journal-reviewer**
subagent for a monthly review, including the lessons file and its "Proposals for Ethan". Write it to
`/mnt/project-files/day-trading-bot/live-state/reviews/monthly-<yyyy-mm>.md` and post it as a GitHub
issue "Monthly review <yyyy-mm>".
If it suggests config changes, open a pull request that edits `config.yaml` with those changes and the
evidence in the description. Ethan merges it or closes it.
