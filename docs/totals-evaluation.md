# Over/under test, December 28, 2026

**No method passed, so over/under picks stay experimental.** The cards still show and grade them at the owner's request, and Details and Season performance say they have not beaten a coin flip. The model, saved forecasts and recorded picks are unchanged.

Rerun with `python -m scripts.evaluate_totals --dataset DATASET --venues VENUES --schedule GAMES_CSV --season 2026 --output NEW_FILE`.

## Rule, fixed before the first run

On held-out seasons a method must have lower Brier score and log loss than always saying 50%, a 95% range for the Brier improvement (resampling weeks) that stays above zero, and more than 52.4% winners, the break-even rate at -110. The current season cannot pass or rescue a method.

## Results against the closing line

| Method | Held out | Record | Win rate | Brier | Log loss | Brier improvement, 95% range | 2026 through Week 16 |
|---|---|---:|---:|---:|---:|---:|---:|
| Current model | 2025 | 130-136 | 48.9% | 0.2557 | 0.7049 | -0.0136 to +0.0028 | 109-125 |
| Current model pulled toward the line | 2025 | 142-130 | 52.2% | 0.2496 | 0.6923 | -0.0033 to +0.0039 | 125-114 |
| Line plus team efficiency | 2025 | 142-130 | 52.2% | 0.2502 | 0.6936 | -0.0057 to +0.0050 | 125-114 |
| Line plus weather and recent scoring | 2015-2025 | 1494-1367 | 52.2% | 0.2498 | 0.6927 | -0.0009 to +0.0013 | 114-125 |
| Always 50% | | | | 0.2500 | 0.6931 | | |

- The current model missed 2025 totals by 10.60 points on average; the closing line missed by 10.39.
- Given the choice on 2024, the second method put **zero** weight on the model: the line alone was better.
- In 2015-2025 games with recorded wind of 15 mph or more, 55.1% went under (216 games). That is too few to rely on, and it uses observed wind rather than a forecast.

## Limits

Closing lines are untimed. Starters, final injury reports and weather are the recorded ones, which flatters every method. Efficiency data starts in 2022, so those methods have one held-out season; a small real edge could go undetected there. Failing this test means unproven, not proven useless.

The live 2026 record on Season performance uses the lines saved before kickoff, so it differs from this retrospective record.

## Sources

[nflverse games.csv](https://github.com/nflverse/nfldata/blob/master/data/games.csv) for lines and results, plus the sources in [data-sources.md](data-sources.md), retrieved December 28, 2026.

SHA-256:

- dataset: `0c3d9dfb5dee2154565404ee18c8df42946423887b998cd7ae7481ef392a774d`
- venues: `9fae3bdcf5fd85e0f345d6e4864540b006cc7d244f1a3ba38348d473eb8f5183`
- schedule: `34ff7d267285cf04fa9b36545a6df54e5f8702b74ad11e28dfad87f5d00b5c6b`
