# Weekly review (Saturdays, 10 AM Eastern)

Schedule: `CRON_TZ=America/New_York 52 9 * * 6`

Follow CLAUDE.md strictly. State lives in `/mnt/project-files/day-trading-bot/live-state/` (journal,
reports, reviews, lessons.md).

1. `pip install -r requirements.txt` if `python -c "import yaml, requests"` fails.
2. Re-grade each weekday of the week that had scans: `python -m bot grade --date YYYY-MM-DD` (this
   completes swing ideas that were still running on the day itself).
3. Run `python -m bot grade --rollup 5` and `python -m bot stats`.
4. Use the **journal-reviewer** subagent to grade the week's closed trades, rejected ideas and screen
   candidates, and to consolidate `lessons.md` (promote, merge or retire lessons; update the scorecard;
   list proposals for Ethan). It never edits code, `config.yaml` or agent files.
5. Write the result to `reviews/weekly-<date>.md` with sections: Summary, Trades graded, Rejected ideas
   in hindsight, Agents vs the screen, Lessons changed this week, Proposals for Ethan, Held over the
   weekend (with hours held). Post it as a GitHub issue "Weekly review <date>".
