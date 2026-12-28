"""Fit the experimental prop model: fit 2024, check 2025, then refit both and report 2026 separately."""
import argparse
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from nfl_predictor.engine import FeatureEngine
from nfl_predictor.features import BASE_NAMES
from nfl_predictor.prop_model import UsageHistory, calibration, fit, load_players, training_rows
from nfl_predictor.storage import read_json, sha256, write_new
from nfl_predictor.totals import CORE, fit_total, predict_total, total_features


def game_contexts(dataset, venues):
    """Each team's projected margin and total, using models trained on earlier weeks only."""
    engine, rows = FeatureEngine(dataset, venues), []
    for game in sorted(dataset["schedule"], key=lambda g: (g["season"], g["week"], g["game_id"])):
        if game["season"] < 2023 or game.get("home_score") is None or (game["game_id"], game["home_team"]) not in engine.team_by_game:
            continue
        features, detail = engine.features(game)
        rows.append({"game_id": game["game_id"], "season": game["season"], "week": game["week"], "margin": game["home_score"] - game["away_score"],
                     "total": game["home_score"] + game["away_score"], "home": game["home_team"], "away": game["away_team"],
                     "home_qb": game["home_qb_id"], "away_qb": game["away_qb_id"], "neutral": game.get("location") == "Neutral",
                     "wind": game.get("wind") if game.get("roof") in {"outdoors", "open"} else 0.,
                     **total_features(engine, game, detail=detail), **{name: features[name] for name in BASE_NAMES}})
    frame = pd.DataFrame(rows)
    contexts = {}
    for (season, week), test in frame[frame.season.ge(2024)].groupby(["season", "week"]):
        train = frame[(frame.season < season) | (frame.season.eq(season) & frame.week.lt(week))]
        margin = predict_total(fit_total(train, BASE_NAMES, 60., "margin"), test, "margin")
        total = predict_total(fit_total(train, CORE, 60.), test)
        for row, m, t in zip(test.itertuples(), margin, total):
            wind = None if pd.isna(row.wind) else float(row.wind)
            contexts[(row.game_id, row.home)] = {"home": not row.neutral, "margin": float(m), "total": float(t), "wind": wind, "qb_id": row.home_qb}
            contexts[(row.game_id, row.away)] = {"home": False, "margin": -float(m), "total": float(t), "wind": wind, "qb_id": row.away_qb}
    return contexts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--venues", type=Path, required=True)
    parser.add_argument("--players", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    frame = load_players(args.players)
    regular = frame[frame.season_type.eq("REG")]
    history = UsageHistory(regular)
    contexts = game_contexts(read_json(args.dataset), read_json(args.venues))
    # Player files and the schedule spell a few team codes differently, so contexts are also keyed by season, week and team.
    by_week = {(int(k[0][:4]), int(k[0][5:7]), k[1]): v for k, v in contexts.items()}
    contexts = {(row.game_id, row.team): by_week[(row.season, row.week, row.team)] for row in regular.itertuples() if (row.season, row.week, row.team) in by_week}
    rows = training_rows(regular, history, contexts, {2024, 2025, 2026})
    first, second, current = (rows[rows.season.eq(year)] for year in (2024, 2025, 2026))
    early = fit(first)
    final = fit(rows[rows.season.isin([2024, 2025])])
    result = {"version": 1, "created_at": datetime.now(timezone.utc).isoformat(), "status": "experimental", "model": final,
              "validation_2025": {"adjusted": calibration(early, second), "usage_only": calibration(early, second, adjusted=False)},
              "diagnostic_2026": {"adjusted": calibration(final, current), "usage_only": calibration(final, current, adjusted=False)},
              "policy": "Fit 2024, check 2025; the released fit uses both. 2026 is reported separately. Lines are synthetic because no historical prop prices were saved.",
              "sources": {path.name: sha256(path) for path in [args.dataset, args.venues, *args.players]}}
    write_new(args.output, result)
    for name in ("validation_2025", "diagnostic_2026"):
        for kind, value in result[name].items():
            print(name, kind, {k: round(v, 4) if isinstance(v, float) else v for k, v in value.items() if k in {"lines", "brier", "rate_brier", "log_loss"}})
    print({k: round(v, 4) for k, v in result["validation_2025"]["adjusted"]["by_stat"].items()})
    print({k: round(v, 4) for k, v in result["validation_2025"]["usage_only"]["by_stat"].items()})
    for row in result["validation_2025"]["adjusted"]["favored_side"]:
        print(row)


if __name__ == "__main__":
    main()
