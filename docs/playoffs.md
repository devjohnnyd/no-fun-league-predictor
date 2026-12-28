# Playoffs

The week picker continues past Week 18 with **Wild Card**, **Divisional**, **Conference Championships** and **Super Bowl**. They use the same cards, props and refresh as the regular season. Matchups come from ESPN's schedule; until teams are set a card says TBD.

## How it works

- Rounds are weeks 19-22 everywhere, as nflverse numbers them. `nfl_predictor/weeks.py` maps them to ESPN and picks the Super Bowl by name, because its ESPN week number varies and the Pro Bowl sits beside it.
- Playoff games live in a separate `postseason` section of the dataset. Regular-season weeks never see it, so their features, fits and records are unchanged. A playoff round adds only that season's earlier playoff games to each team's form.
- Models are trained on regular-season games. Home field, rest (including the top seed's bye) and a neutral Super Bowl are inputs. Playoff overtime cannot end in a tie, so tied margins are removed from spread chances.
- The next round's picks stay blocked until every game of the previous round has statistics.
- Playoff picks are never added to the season performance page. Each round shows its own record and a running playoff total.

## Playoff chances

`nfl_predictor/bracket.py` plays out the rest of the season 10,000 times with the winner model, using a released forecast when one exists for the actual game. The bracket is reseeded each round. It updates with each refresh from Week 15 on.

Before Week 18 ends the field is projected with simplified tiebreakers (head-to-head, division record, conference record, then a coin flip). Strength of victory and common games are not modeled. Simulations that contradict an official clinch or elimination are thrown out. After Week 18 the official seeds are used. Quarterbacks are whoever took most of the last four games' dropbacks, so later injuries are not included.

## Past postseasons

`scripts/evaluate_postseason.py` trains on what came before each postseason and scores 2023-2025. That is only **39 games**, 13 a year.

| Method | Correct | Brier | Log loss |
|---|---:|---:|---:|
| Winner model | 29 / 39 | 0.195 | 0.579 |
| Same, dropping Week 18 for teams that rested their quarterback | 28 / 39 | 0.194 | 0.577 |
| Independent Elo | 25 / 39 | 0.213 | 0.617 |
| Closing moneyline (untimed) | 24 / 39 | 0.207 | 0.600 |
| Home team's usual rate | 27 / 39 | 0.236 | 0.664 |

The model beat the home-team rate by 0.041 Brier (95% range 0.011 to 0.068). The average margin miss was 9.7 points and the average total miss was 10.5. These are retrospective: actual starters, final injury reports and observed weather were used. Beating the closing line over 39 games is not evidence of an edge.

Ignoring a rested team's Week 18 made almost no difference, so it was **not** adopted. Week 18 still counts in a team's form even if its starters sat.
