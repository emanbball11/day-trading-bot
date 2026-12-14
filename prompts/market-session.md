# Market session (weekdays, scans every 10 minutes 9:40 AM to 3:20 PM Eastern)

Scheduled tasks normally run at most hourly, so each run covers one hour and loops inside it:
`CRON_TZ=America/New_York 38 9-14 * * 1-5` (sessions start 9:38, 10:38, ... 2:38 and each ends
by :35 of the next hour, so they never overlap). If this project allows a 10-minute schedule, a run
can instead do a single pass of steps 2 to 4.

Follow CLAUDE.md strictly. State lives in `/mnt/project-files/day-trading-bot/live-state/` (`<data>` below).
Do not commit state to git. Most passes should end at the screen with no agent work; that is normal.

1. `pip install -r requirements.txt` if `python -c "import yaml, requests"` fails.
2. Loop: run `python -m bot tick --session-minutes 57` (Bash timeout 10 minutes). It waits for the next
   5-minute mark and prints `slot`:
   - `"scan"`: do the scan pipeline (step 3), then loop.
   - `"monitor"`: run `python -m bot monitor --if-active`. If it prints `alerts`, open or comment on the
     GitHub issue "Bot alert <date>". Check `python -m bot news-check` if anything is held: for each
     flagged headline, ask the **news-analyst** whether it breaks the trade; only if it clearly does,
     run `python -m bot exit SYM --reason "<one line>"`. Then loop.
   - `"done"`: finish with step 4.
3. Scan pipeline:
   a. `python -m bot monitor`. If the output has `alerts`, open or comment on the GitHub issue "Bot alert <date>".
   b. `python -m bot screen`. Stop this pass if `new_trades_allowed` is false, `open_slots` is 0, or
      `candidates` is empty.
   c. Every agent below reads the lessons file itself (`python -m bot lessons`). On the day's first
      scan, if `<data>/runs/<date>/catalyst-scores.json` is missing, the pre-market run failed: run
      `python -m bot catalysts --hours 18` and the **catalyst-analyst** first (lesson L7).
      Once per session (first scan) and whenever an hour has passed since the last one: run
      `python -m bot catalysts --hours 2` and use the **catalyst-analyst** subagent on the output.
   d. Use the **scout** subagent on the candidates file the screen printed, with the open slot count.
   e. Run `python -m bot reviewed <every symbol in that candidates file>` so later scans skip them
      (a name comes back after 60+ minutes only on a new high of day or a VWAP reclaim). If the scout picked nothing, stop this pass.
   f. Use the **chart-analyst** subagent on the scout's picks (with their style tags). Drop every "reject".
   g. Use the **news-analyst** subagent on the rest. ETFs have no earnings: `null` for `next_earnings`.
   h. For each remaining symbol, use the **skeptic** subagent in a separate call, giving it only the plan,
      the `python -m bot data` output and the news notes.
   i. Write `<data>/runs/<date>/ideas-<HHMM>.json`:
      ```json
      {"date": "<date>", "ideas": [{"symbol": "XYZ", "style": "intraday", "entry": 0.0, "stop": 0.0,
        "target": 0.0, "conviction": 0, "skeptic_veto": false, "next_earnings": "YYYY-MM-DD or null",
        "catalyst": "insider_buy | 13d | 13g | deal | news | null", "catalyst_news_time": "ISO time or null",
        "thesis": "one sentence", "chart_notes": "...", "news_notes": "...", "catalyst_notes": "...",
        "skeptic_notes": "..."}]}
      ```
      Copy the agents' numbers exactly; take `catalyst` and `catalyst_news_time` from
      `catalyst-scores.json`. Then run `python -m bot propose <data>/runs/<date>/ideas-<HHMM>.json`.
   j. `require_approval` is false for this bot: run `python -m bot execute` right away (proposals
      expire after 10 minutes).
4. Finish with a short summary: scans run, candidates seen, trades proposed, trades placed, alerts.
