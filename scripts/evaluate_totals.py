"""Can any over/under model beat a coin flip against the closing line on seasons it never saw?

Rule fixed before the first run. A method passes only if, on its held-out seasons, all of these hold:
  1. lower Brier score AND lower log loss than always saying 50%;
  2. the 95% range of the Brier improvement, resampling whole weeks, stays above zero;
  3. its side wins more than 52.4% of decided games, the break-even rate at the usual -110 price.
The current season is reported separately and can neither pass nor rescue a method.

Settings are chosen on earlier seasons only. Closing lines are untimed, and starters, injury reports and weather are the
recorded ones, which flatters every method: a failure here is firmer evidence than a pass would be.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from nfl_predictor.engine import FeatureEngine
from nfl_predictor.model import scores
from nfl_predictor.storage import read_json, sha256, write_new
from nfl_predictor.totals import CONTEXT, CORE, fit_total, line_analysis, predict_total, total_features

BREAK_EVEN = 110 / 210
SCHEDULE = ["total_line", "wind_known", "dome", "cold_known", "division", "short_week", "late", "scoring_form", "over_form"]


def over_chance(shift, residuals):
    """Chance of finishing over the line, pushes aside, when the projection sits `shift` points above it."""
    outcome = shift + residuals
    over, under = (outcome > 0).sum() + 1, (outcome < 0).sum() + 1
    return over / (over + under)


def measure(rows, draws=4000):
    rows = rows[rows.total.ne(rows.total_line)]
    y, p = rows.total.gt(rows.total_line).to_numpy(int), rows.p.to_numpy(float)
    decided = p != .5
    gain = pd.Series(.25 - (p - y) ** 2, index=pd.MultiIndex.from_frame(rows[["season", "week"]]))
    weeks = gain.groupby(level=[0, 1]).agg(["sum", "size"]).to_numpy(float)
    picks = np.random.default_rng(7).integers(0, len(weeks), (draws, len(weeks)))
    means = weeks[picks, 0].sum(1) / weeks[picks, 1].sum(1)
    result = scores(y, p)
    wins = int(((p[decided] > .5) == y[decided]).sum())
    low, high = np.quantile(means, [.025, .975])
    return {"games": len(y), "wins": wins, "losses": int(decided.sum()) - wins, "winRate": wins / max(1, int(decided.sum())),
            "brier": result["brier"], "logLoss": result["log_loss"], "brierGain": float(gain.mean()), "gain95": [float(low), float(high)],
            "passes": bool(result["brier"] < .25 and result["log_loss"] < np.log(2) and low > 0 and wins / max(1, int(decided.sum())) > BREAK_EVEN)}


def rolling(frame, year, names, alpha, target, through=18):
    """Fit before each week on everything earlier; `edge` is points against the line, so the line itself is the starting point."""
    output = []
    for week in sorted(frame.loc[frame.season.eq(year) & frame.week.le(through), "week"].unique()):
        train = frame[frame.season.lt(year) | (frame.season.eq(year) & frame.week.lt(week))]
        test = frame[frame.season.eq(year) & frame.week.eq(week)].copy()
        test["predicted"] = predict_total(fit_total(train, names, alpha, target), test, target)
        output.append(test)
    return pd.concat(output, ignore_index=True)


def efficiency_methods(dataset, venues, lines, season):
    engine, rows = FeatureEngine(dataset, venues), []
    for game in dataset["schedule"]:
        if game["season"] >= 2023 and game.get("home_score") is not None and game["game_id"] in lines.index and (game["game_id"], game["home_team"]) in engine.team_by_game:
            total, line = game["home_score"] + game["away_score"], lines[game["game_id"]]
            rows.append({"game_id": game["game_id"], "season": game["season"], "week": game["week"], "total": total, "total_line": line,
                         "edge": total - line, **total_features(engine, game)})
    frame = pd.DataFrame(rows).sort_values(["season", "week", "game_id"])
    first = frame[frame.season.eq(2023)]
    names = [name for name in CORE + CONTEXT if first[name].notna().sum() >= 30 and first[name].nunique() > 1]
    tuned = {}
    for target, columns in (("total", names), ("edge", [*names, "total_line"])):
        trials = [(rolling(frame, 2024, columns, alpha, target), alpha) for alpha in ((15., 60., 150.) if target == "total" else (60., 300., 1500., 6000.))]
        tuned[target] = min(trials, key=lambda item: float((item[0][target] - item[0].predicted).abs().mean()))
    current, alpha = tuned["total"]
    residuals = (current.total - current.predicted).to_numpy()
    anchored, anchored_alpha = tuned["edge"]
    anchored_residuals = (anchored.edge - anchored.predicted).to_numpy()

    def chances(rows, weight=1.):
        return [over_chance(weight * (p - line), residuals) for p, line in zip(rows.predicted, rows.total_line)]
    # How far to move from the line toward the model, chosen on 2024 alone; zero is allowed and means "no opinion".
    weight = min((0., .1, .2, .3, .5, .75, 1.), key=lambda w: measure(current.assign(p=chances(current, w)), 10)["brier"])
    found = {}
    for label, year in (("heldOut", 2025), ("currentSeason", season)):
        rows, near = rolling(frame, year, names, alpha, "total"), rolling(frame, year, [*names, "total_line"], anchored_alpha, "edge")
        shown = []
        for predicted, line in zip(rows.predicted, rows.total_line):
            samples = np.maximum(0, np.rint(predicted + residuals))
            a = line_analysis({"total_samples": samples}, line)
            shown.append(a["over_probability"] / (a["over_probability"] + a["under_probability"]))
        for name, value in (("current model", rows.assign(p=shown)), ("current model pulled toward the line", rows.assign(p=chances(rows, weight))),
                            ("line plus team efficiency", near.assign(p=[over_chance(s, anchored_residuals) for s in near.predicted]))):
            found.setdefault(name, {})[label] = measure(value)
            found[name][label]["pointsMissed"] = float((value.total - (value.predicted + (value.total_line if "plus" in name else 0))).abs().mean())
            found[name][label]["lineMissed"] = float((value.total - value.total_line).abs().mean())
    return found, {"alpha": alpha, "anchoredAlpha": anchored_alpha, "weightOnModel": weight, "tunedOn": 2024, "heldOut": [2025]}


def schedule_frame(schedule):
    games = schedule[schedule.game_type.eq("REG") & schedule.total_line.notna() & schedule.home_score.notna()].sort_values(["season", "week", "game_id"])
    history, rows = {}, []
    for (season, week), group in games.groupby(["season", "week"], sort=True):
        for g in group.itertuples():
            recent = [history.get((season, team), [])[-6:] for team in (g.home_team, g.away_team)]
            form = lambda index: float(np.mean([np.mean([r[index] for r in side]) for side in recent])) if all(len(side) >= 3 for side in recent) else 0.
            indoor = g.roof in ("dome", "closed")
            rows.append({"game_id": g.game_id, "season": season, "week": week, "total": g.home_score + g.away_score, "total_line": g.total_line,
                         "edge": g.home_score + g.away_score - g.total_line, "wind_known": 0. if indoor else g.wind, "dome": float(indoor),
                         "cold_known": 0. if indoor else max(0., 45 - g.temp) if pd.notna(g.temp) else np.nan, "division": float(g.div_game),
                         "short_week": float(min(g.home_rest, g.away_rest) < 6), "late": float(week >= 14),
                         "scoring_form": form(0) - g.total_line if all(len(s) >= 3 for s in recent) else 0., "over_form": form(1)})
        for g in group.itertuples():  # Only after the whole week is described, so no game sees its own week.
            for team in (g.home_team, g.away_team):
                history.setdefault((season, team), []).append((g.home_score + g.away_score, g.home_score + g.away_score - g.total_line))
    return pd.DataFrame(rows)


def long_method(schedule, season):
    """Many more seasons, using only what the public schedule records: line, weather, rest, division and recent scoring."""
    frame = schedule_frame(schedule)

    def run(years, alpha):
        output = []
        for year in years:
            train, test = frame[frame.season.lt(year)], frame[frame.season.eq(year)].copy()
            model = fit_total(train, SCHEDULE, alpha, "edge")
            residuals = (train.edge - predict_total(model, train, "edge")).to_numpy()
            test["predicted"] = predict_total(model, test, "edge")
            test["p"] = [over_chance(shift, residuals) for shift in test.predicted]
            output.append(test)
        return pd.concat(output, ignore_index=True)
    alpha = min((30., 300., 3000., 30000.), key=lambda a: measure(run(range(2006, 2015), a), 10)["brier"])
    held = run(range(2015, season), alpha)
    windy = held[held.wind_known.ge(15)]
    return {"line plus weather and recent scoring": {"heldOut": measure(held), "currentSeason": measure(run([season], alpha))}}, \
        {"alpha": alpha, "tunedOn": "2006-2014", "heldOut": [2015, season - 1],
         "bySeason": {int(y): measure(g, 10)["winRate"] for y, g in held.groupby("season")},
         "windAtLeast15": {"games": len(windy), "underRate": float(windy.edge.lt(0).sum() / windy.edge.ne(0).sum())}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--venues", type=Path, required=True)
    parser.add_argument("--schedule", type=Path, required=True, help="nflverse games.csv, whose total_line is the closing line")
    parser.add_argument("--season", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    schedule = pd.read_csv(args.schedule, low_memory=False)
    lines = schedule.dropna(subset=["total_line"]).set_index("game_id").total_line
    methods, settings = efficiency_methods(read_json(args.dataset), read_json(args.venues), lines, args.season)
    longer, long_settings = long_method(schedule, args.season)
    methods.update(longer)
    result = {"created_at": datetime.now(timezone.utc).isoformat(), "rule": __doc__, "breakEven": BREAK_EVEN, "methods": methods,
              "settings": {"efficiency": settings, "schedule": long_settings}, "anyPass": any(m["heldOut"]["passes"] for m in methods.values()),
              "source_sha256": {name: sha256(getattr(args, name)) for name in ("dataset", "venues", "schedule")}}
    write_new(args.output, result)
    for name, found in methods.items():
        for label, m in found.items():
            print(f"{name:40} {label:13} {m['wins']}-{m['losses']} {m['winRate']:.1%} Brier {m['brier']:.4f} log {m['logLoss']:.4f} gain {m['brierGain']:+.4f} [{m['gain95'][0]:+.4f},{m['gain95'][1]:+.4f}] {'PASS' if m['passes'] else 'no'}"
                  + (f" miss {m['pointsMissed']:.2f} vs line {m['lineMissed']:.2f}" if "pointsMissed" in m else ""))
    print(settings, long_settings, sep="\n")


if __name__ == "__main__":
    main()
