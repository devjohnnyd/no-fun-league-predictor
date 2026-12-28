"""Score past playoff games with models trained only on what came before that postseason."""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from nfl_predictor.engine import FeatureEngine
from nfl_predictor.features import BASE_NAMES
from nfl_predictor.market import elo_probability, remove_margin
from nfl_predictor.model import fit, predict, scores
from nfl_predictor.research import feature_frame
from nfl_predictor.storage import read_json, sha256, write_new
from nfl_predictor.totals import CORE, fit_total, predict_total, total_features
from nfl_predictor.weeks import LAST_WEEK, dataset_for, is_playoff


def rested(engine, season):
    """Playoff teams whose usual starter took under half of the Week 18 dropbacks but started their first playoff game."""
    result = set()
    playoffs = [g for g in engine.schedule.values() if g["season"] == season and is_playoff(g["week"])]
    for team in {g[side] for g in playoffs for side in ("home_team", "away_team")}:
        shares = {}
        for game in engine.history(team, season, 19):
            if game["season"] == season and game["week"] >= 14:
                rows = engine.qbs_by_game_team[(game["game_id"], team)]
                total = sum(r["db"] for r in rows)
                for r in rows:
                    shares.setdefault(r["pid"], {})[game["week"]] = r["db"] / total
        usual = max(shares, key=lambda pid: sum(v for week, v in shares[pid].items() if week < 18))
        first = min((g for g in playoffs if team in (g["home_team"], g["away_team"])), key=lambda g: g["week"])
        starter = first["home_qb_id" if first["home_team"] == team else "away_qb_id"]
        if starter == usual and shares[usual].get(18, 0.) < .5:
            result.add(team)
    return result


def without_week_18(dataset, season, teams):
    """The same data with a resting team's Week 18 efficiency removed from its own form."""
    games = {g["game_id"] for g in dataset["schedule"] if g["season"] == season and g["week"] == 18}
    return {**dataset, "team_games": [r for r in dataset["team_games"] if not (r["game_id"] in games and r["team"] in teams)]}


def evaluate(dataset, venues, seasons):
    regular = feature_frame({**dataset, "schedule": dataset["schedule"]}, venues)
    engine = FeatureEngine(dataset, venues)
    score_rows = []
    for game in dataset["schedule"]:
        if game["season"] >= 2023 and game.get("home_score") is not None and (game["game_id"], game["home_team"]) in engine.team_by_game:
            features, detail = engine.features(game)
            score_rows.append({"season": game["season"], "week": game["week"], "margin": game["home_score"] - game["away_score"], "total": game["home_score"] + game["away_score"],
                               **total_features(engine, game, detail=detail), **{n: features[n] for n in BASE_NAMES}})
    points, output, rest = pd.DataFrame(score_rows), [], {}
    for season in seasons:
        merged = dataset_for(dataset, season, LAST_WEEK)
        live = FeatureEngine(merged, venues)
        rest[season] = sorted(rested(live, season))
        trimmed = FeatureEngine(without_week_18(merged, season, set(rest[season])), venues)
        train = regular[regular.season.le(season) & regular.target.isin([0, 1])]
        names = [n for n in BASE_NAMES if train[n].notna().sum() >= 30 and train[n].dropna().std() > 1e-8]
        model = fit(train, names, 60.)
        prior = points[points.season.le(season)]
        margin_model, total_model = fit_total(prior, BASE_NAMES, 60., "margin"), fit_total(prior, CORE, 60.)
        home_rate = float(train.target.mean())
        for game in sorted((g for g in merged["schedule"] if g["season"] == season and is_playoff(g["week"])), key=lambda g: (g["week"], g["game_id"])):
            features, detail = live.features(game)
            plain = pd.DataFrame([features])
            other = pd.DataFrame([trimmed.features(game)[0]])
            try:
                market = remove_margin(game["home_moneyline"], game["away_moneyline"])["home_probability"]
            except (TypeError, ValueError):
                market = None
            output.append({"game_id": game["game_id"], "season": season, "week": game["week"], "target": int(game["home_score"] > game["away_score"]),
                           "model": float(predict(model, plain)[0]), "without_rested_week_18": float(predict(model, other)[0]),
                           "elo": elo_probability(merged, game), "home_rate": .5 if game["location"] == "Neutral" else home_rate, "closing_market": market,
                           "margin_error": abs(game["home_score"] - game["away_score"] - float(predict_total(margin_model, plain, "margin")[0])),
                           "total_error": abs(game["home_score"] + game["away_score"] - float(predict_total(total_model, pd.DataFrame([total_features(live, game, detail=detail)]))[0]))})
    return pd.DataFrame(output), rest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--venues", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    seasons = [2023, 2024, 2025]
    frame, rest = evaluate(read_json(args.dataset), read_json(args.venues), seasons)
    kinds = ["model", "without_rested_week_18", "elo", "home_rate", "closing_market"]
    metrics = {kind: scores(frame.target, frame[kind].astype(float)) for kind in kinds}
    rng = np.random.default_rng(7)
    losses = (frame.model - frame.target) ** 2 - (frame.home_rate - frame.target) ** 2
    samples = [losses.iloc[rng.integers(0, len(losses), len(losses))].mean() for _ in range(2000)]
    result = {"seasons": seasons, "games": len(frame), "metrics": metrics, "by_season": {str(s): scores(g.target, g.model) for s, g in frame.groupby("season")},
              "model_minus_home_rate_brier": {"mean": float(losses.mean()), "interval_95": np.quantile(samples, [.025, .975]).tolist()},
              "margin_mae": float(frame.margin_error.mean()), "total_mae": float(frame.total_error.mean()), "rested_week_18": {str(k): v for k, v in rest.items()},
              "picks": frame.to_dict("records"), "sources": {p.name: sha256(p) for p in (args.dataset, args.venues)},
              "caveat": "Actual starting quarterbacks, final injury reports and observed weather are used; only 13 playoff games are played each year."}
    write_new(args.output, result)
    print(pd.DataFrame(metrics).T.to_string())
    print({k: result[k] for k in ("games", "by_season", "model_minus_home_rate_brier", "margin_mae", "total_mae", "rested_week_18")})


if __name__ == "__main__":
    main()
