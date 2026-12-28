# Top player props

Experimental. Each refresh lists up to three player props that look most likely to hit among games that have not started. Nothing here is a guarantee, and no bet is ever placed.

## How a pick is made

1. **Prices.** Bovada's public odds pages, full-game markets only. Over/under pairs have the sportsbook's margin removed. Anytime-touchdown prices are one-sided, so their implied chance still includes the margin and reads high.
2. **Estimate.** Each player's recent production (this season weighted over last), adjusted for the opponent's allowed production by position, our projected margin and total, wind, a changed quarterback, and home field. The chance comes from how far past players finished from the same kind of projection.
3. **Left out.** Props priced shorter than -200, players with any injury designation, quarterbacks other than the projected starter, players with little recent usage, and props where our estimate and the price differ by more than 15 points, which usually means we are missing news.
4. **Ranking.** The average of our estimate and the price's implied chance, one prop per player. Fewer than three qualify: fewer are shown.

Lists are saved with their issue time in `props.sqlite3` in the tracker state directory. A pick whose game has started is never replaced. Finished games are graded from the ESPN box score: Won, Lost, Push, or No action when the player did not appear. Back that file up with the line ledger.

## What the test shows

`scripts/train_props.py` fits 2024 and checks 2025; the released fit uses both, with 2026 reported separately. Lines are synthetic (0.6, 0.85, 1.1 and 1.4 times usual output) because no historical prop prices were saved.

| Check | Lines | Brier | Usage only | Average hit rate |
|---|---:|---:|---:|---:|
| 2025 | 30,114 | 0.2069 | 0.2072 | 0.2086 |
| 2026 through Week 16 | 24,402 | 0.2056 | 0.2064 | 0.2094 |

Favored sides estimated at 60-65% hit 62.7% of the time and 65-70% hit 68.1% in 2025. This supports calibration at synthetic lines. It does **not** show an edge over a sportsbook, and picking the three highest estimates favors estimates that happen to be too high.

## Contract incentives

`data/incentives/SEASON.json` lists targets with a source link and date, marked **confirmed** (published contract terms or a reporter quoting them) or **reported** (secondary sources). Current totals are recomputed from player statistics. An incentive appears on a prop only when the target is realistically reachable that week and its conditions are not still open. Playoff games ignore them.

We compared usage in Weeks 17-18 of 2023-2025 for players close to a round-number milestone with players who were not. Contract terms for past seasons were not available, so milestones stand in for them.

| Stat | Near / not near | Usage difference | 95% range |
|---|---:|---:|---:|
| Targets, near a yardage mark | 269 / 478 | -2.7% | +/- 7.7 |
| Targets, near a catch mark | 283 / 464 | -2.9% | +/- 7.8 |
| Carries, near a yardage mark | 125 / 147 | +3.7% | +/- 11.9 |

No bump is supported. A 3% experimental adjustment is shown beside the plain estimate and never decides which props are listed.
