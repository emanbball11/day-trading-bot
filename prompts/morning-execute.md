# Morning execution (weekdays, 9:45 AM Eastern)

Only needed when `require_approval: true`. In autonomous mode the hourly scan executes trades itself.

Follow CLAUDE.md strictly. You are only a runner here: no analysis, no judgment calls about trades.

1. Make sure your checkout is the latest `main` (proposals merged by Ethan live in `proposals/`).
2. Run `python -m bot execute`.
3. If the command errored, open a GitHub issue "Bot alert <date>: execute failed" with the error output.
4. Finish with one line per placed or skipped trade.
