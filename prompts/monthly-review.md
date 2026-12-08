# Monthly review (first Saturday of the month, 11 AM Eastern)

Schedule: `CRON_TZ=America/New_York 47 10 1-7 * 6`

Follow CLAUDE.md strictly. State lives in `/mnt/project-files/day-trading-bot/live-state/` (journal, reports, status).

Use the **journal-reviewer** subagent for a monthly review. Write it to `/mnt/project-files/day-trading-bot/live-state/reviews/monthly-<yyyy-mm>.md` and post it as a GitHub issue "Monthly review <yyyy-mm>".
If it suggests config changes, open a pull request that edits `config.yaml` with those changes and the
evidence in the description. Ethan merges it or closes it.
