# Hourly scan (weekdays, every hour 10 AM to 3 PM Eastern)

Schedule: `CRON_TZ=America/New_York 0 10-15 * * 1-5`

You are running the swing trading bot's scan in this repo. Follow CLAUDE.md strictly.
Most hours should end at step 3 with no agent work; that is normal and keeps usage low.

State (journal, kill switch, review cache, proposals, runs) is saved automatically to the project's
shared folder `/mnt/project-files/trading-bot/live-state/`. Do not commit state to git.
Below, `<data>` means that folder.

1. `pip install -r requirements.txt` if `python -c "import yaml, requests"` fails.
2. Run `python -m bot monitor`. If the output has `alerts`, open a GitHub issue "Bot alert <date>".
3. Run `python -m bot screen`. Stop here if `new_trades_allowed` is false, `open_slots` is 0, or
   `candidates` is empty.
4. Use the **scout** subagent on `<data>/runs/<date>/candidates.json` with the open slot count. The list
   has stocks and ETFs; ETFs (broad index, sector, bonds, gold, commodities) are welcome when their
   setup is as good as a stock's. Save its answer to `<data>/runs/<date>/scout-<hour>.json`.
5. Run `python -m bot reviewed <every symbol in candidates.json>` so the next hours skip them for a few
   days. If the scout picked nothing, stop.
6. Use the **chart-analyst** subagent on the scout's picks. Drop every "reject".
7. Use the **news-analyst** subagent on the rest. ETFs have no earnings: `null` for `next_earnings`.
8. For each remaining symbol, use the **skeptic** subagent in a separate call, giving it only the plan,
   the `python -m bot data` output and the news notes.
9. Write `<data>/runs/<date>/ideas-<hour>.json`:
   ```json
   {"date": "<date>", "ideas": [{"symbol": "XYZ", "entry": 0.0, "stop": 0.0, "target": 0.0,
     "conviction": 0, "skeptic_veto": false, "next_earnings": "YYYY-MM-DD or null",
     "thesis": "one sentence", "chart_notes": "...", "news_notes": "...", "skeptic_notes": "..."}]}
   ```
   Copy the agents' numbers exactly. Then run `python -m bot propose <data>/runs/<date>/ideas-<hour>.json`.
10. Check `require_approval` in `config.yaml`:
    - **false (autonomous, paper only):** run `python -m bot execute`.
    - **true:** copy `<data>/proposals/<date>.*` into the repo's `proposals/` folder on your working
      branch, push it, and open a pull request into main titled "Trade proposals <date>" with the `.md`
      as the body. Do not run execute; the morning task executes only proposals merged into main.
11. Finish with a short summary: candidates seen, trades proposed, trades placed.
