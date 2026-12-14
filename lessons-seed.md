# Day bot lessons

What the bot has learned from hindsight grading (`python -m bot grade`). Every agent reads this before
it works. Lessons are advice, never rules: code still enforces every limit in `config.yaml`, and nothing
here can loosen a hard filter, the risk limits or the skeptic's veto. When a lesson changes your call,
name its id (for example "L3") in your notes so the reviews can check whether it helped.

Status: **active** = seen on 2+ days, use it. **watching** = seen once, weigh it lightly and note
whether it held. The end-of-day review adds evidence; the weekly review promotes, merges or retires
lessons and keeps at most 15 active ones. Ideas that need a code or config change go under
"Proposals for Ethan" and are never applied by a run.

## Lessons

### L1 (scout) Early 5-minute RSI above 80 is not a reason to skip a strong opener. watching
Dec 11: the four 9:50-10:10 candidates with rsi5 over 80 (UAL 82, DAL 83, PDD 88, META 81) were the
best group: UAL, DAL and PDD hit the screen's first target by 11:25, META ended +1.1R. Before about
10:15 the RSI comes from 1 to 4 delayed bars and mostly measures the opening gap. Still avoid names
far above VWAP (more than ~3%). Evidence: 1 day, 4 names.

### L2 (scout) Prefer gap-and-hold names: up 3%+, relative volume 2x+, holding above VWAP. watching
Dec 11: UAL, DAL, AVGO, PDD (all up 3-7% on 2-3x volume at 9:50) reached their targets by 11:30. Slow
names up under 2.5% (V, YUM, TDG) drifted and ended between -0.5R and flat. Evidence: 1 day, 16 names.

### L3 (skeptic, chart) Don't mark down a setup only because the 5-minute bars are delayed. watching
The free data plan always lags ~16 minutes; the live price is current. AVGO (conviction 4, partly for
"stale data") would have hit its 2.8R target within an hour of the 9:52 entry. Judge the setup on the
live price against VWAP and the opening range. Evidence: 1 idea.

### L4 (chart, skeptic) In very volatile names, a stop just under the opening-range low gets swept. watching
Dec 11 MU (daily ATR 8.9%): entry 735, stop 721.9 just under the 722.41 low. Price fell through the stop
in the first 5 minutes, then closed at 757.7 (would have been +1.7R). The skeptic called this exact
risk. For daily ATR above ~5%, put the stop clearly below the obvious low (about 0.5 x atr5 under it)
if the risk still fits, or pass. Evidence: 1 idea.

### L5 (skeptic) A fresh, strong catalyst on heavy volume can beat a bearish market. watching
AVGO after a beat-and-raise with a $20B buyback on 3x volume ran to its target on Dec 11 while SPY was
below its 200-day average. The code already halves size and caps positions in a bear regime, so don't
cut conviction a second time for the regime alone. Evidence: 1 idea.

### L6 (chart) Intraday targets far away rarely get hit after mid-morning. watching
Dec 11: 8 of 16 candidates were still open at the 3:45 close-out. On average they reached +1.6R at
their best but ended at +0.65R. Targets hit came early (10:25 to 12:30). For entries after ~11:00,
prefer a target at a nearby level you can show on the chart. Evidence: 1 day, 16 names.

### L7 (process) Check the catalyst file exists before the first scan. active
Dec 11 the pre-market catalyst scan crashed (fixed in PR #1), so no idea had catalyst input all day. If
`runs/<date>/catalyst-scores.json` is missing at the first scan, run `python -m bot catalysts --hours 18`
and the catalyst analyst before the scout. Evidence: Dec 11.

## Scorecard (update weekly)

| Week | Closed trades | Avg R | Ideas rejected | Rejected that would have won | Screen candidates avg R | Agents' picks avg R | Passed over avg R |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Dec 7-11 | 0 | - | 3 | 2 (AVGO +2.8R, XLRE +0.1R); MU would have lost 1R | +0.65R (16 names, Dec 11) | +0.45R (3) | +0.70R (13) |

## Proposals for Ethan (not applied)

- **Let a reviewed name come back later in the day.** Dec 11 every candidate was reviewed by 10:30; the
  next 28 scans (10:40 to 3:20) sent nothing new to the agents. A name judged at 9:50 on one delayed
  bar can't be looked at again at 11:00 when the picture is clearer. Idea: a reviewed name returns after
  60-90 minutes if it makes a new high of day or reclaims VWAP. Code change in `bot/reviewed.py` and
  the screen; needs Ethan's OK.
- **Nearer first target late in the day** (see L6): e.g. first leg at +1.5R for entries after 11:00.
  Config change; wait for 30+ graded samples.
