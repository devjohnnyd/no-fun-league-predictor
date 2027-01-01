# Card checker

The dashboard’s Cards tab, for photographed parlay cards, progressive cards and prop boards. It never places a bet. The tab appears only where the server says it can read cards: with the command below, or on the hosted site once its password is set (see the johnnydai README).

```bash
pip install -e ".[cards]"
(cd web && npm install && npm run build)
python -m nfl_predictor cards
```

Open http://127.0.0.1:4180/ and choose **Cards**. Games and Props show the hosted tracker’s saved data. Photo reading uses Claude Opus 5.6 and needs `ant auth login` or `ANTHROPIC_API_KEY` ([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)). That model requires 30-day data retention at Anthropic. Everything else works without credentials, using a saved card in `work/cards/`.

Forecasts come from the hosted tracker. Use `--feed FILE` for a saved `live-week.json`. The page only reads forecasts; it never issues one.

## Steps

1. **Photos.** Up to four, of one card. Claude first works out the kind of card, then reads it. A kind we cannot score is refused with a description, not forced into one we can. The browser shrinks them and drops location data. The server does not save them.
2. **Confirm.** Nothing is scored until the person ticks that they checked it. Unreadable lines stay blank. A row whose two lines do not fit the card's usual shift is marked, because that usually means a misread number.
3. **Result.** The confirmed card and result are saved under the ignored `work/cards/scored/`.

## Printed cards

A ticket of N picks returning R per dollar needs each pick to win R^(-1/N) of the time. "19 to 1" returns 20; "19 for 1" returns 19. A side passes only if it clears that rate by two points in **both** of these:

- **Our model:** the saved pregame distribution at the printed line.
- **Sportsbook line:** the same spread of results, centered on the latest sportsbook line.

A ticket is suggested only when enough sides from different games pass. Otherwise the answer is "No good bet here". Over/unders are never suggested because they [have not beaten a coin flip](totals-evaluation.md). Started games, missing forecasts, changed quarterbacks, missing lines and forecasts more than a day old are not estimated. Chances are never multiplied into a chance for the whole card.

The two-point cushion is a judgment, not a fitted value, and a pass is not proof of an edge.

## Progressive cards

Every game on the card must be picked, and a perfect card wins the jackpot. The page marks each sportsbook favorite, with our model as a second opinion. It then compares the typical pick (the geometric mean) with the rate the jackpot needs: (jackpot / bet)^(-1/N). Over/unders always count as coin flips; if the sportsbook line has moved off the printed one, the side it moved toward is marked.

It also shows how many ways the jackpot could be split before the card stops breaking even by the sportsbook's numbers. One started game or missing forecast blocks the whole card, because there are no optional picks. These are labeled as fun bets: one miss loses.

## Prop boards

These are labeled as fun bets. Each part's chance is the average of the [prop model](props.md) and Bovada's price, or whichever one exists. If they differ by more than 15 points, the lower is used. One-sided prices include the sportsbook's margin, so they run high. Quarterback touchdowns use the price alone.

Bets are ranked by their typical part (the geometric mean) against the rate the odds need. A bet with hidden parts, or any part we cannot estimate, is not ranked. Parts in the same game move together, which makes the comparison rougher.
