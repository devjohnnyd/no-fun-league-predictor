"""Experimental player-prop estimates: recent usage, opponent, game flow, wind and quarterback changes.

Projection weights are fitted on one season and checked on the next. There are no saved historical prop prices,
so the evaluation measures calibration at synthetic lines. It cannot show an edge over a sportsbook.
"""
from collections import defaultdict
import math

import numpy as np
import pandas as pd

from .features import normalize_team

# stat -> (display name, positions, smallest projection worth estimating)
STATS = {
    "passing_yards": ("passing yards", {"QB"}, 120), "attempts": ("pass attempts", {"QB"}, 18),
    "completions": ("completions", {"QB"}, 11), "passing_tds": ("passing TDs", {"QB"}, .7),
    "rushing_yards": ("rushing yards", {"QB", "RB"}, 15), "carries": ("rush attempts", {"QB", "RB"}, 4),
    "receiving_yards": ("receiving yards", {"WR", "TE", "RB"}, 15), "receptions": ("receptions", {"WR", "TE", "RB"}, 1.8),
    "touchdowns": ("touchdown", {"WR", "TE", "RB"}, .12),
}
PASS_GAME = {"passing_yards", "attempts", "completions", "passing_tds", "receiving_yards", "receptions"}
FACTORS = ["opponent", "margin", "total", "wind", "new_qb", "home"]
OPPORTUNITY = {"rushing_yards": "carries", "carries": "carries", "receiving_yards": "receptions", "receptions": "receptions",
               "passing_yards": "attempts", "attempts": "attempts", "completions": "attempts", "passing_tds": "attempts", "touchdowns": "touchdowns"}
DECAY, PRIOR_SEASON, MIN_GAMES = .88, .35, 4
SHRINK_GAMES = 2.
CUTS = np.linspace(.0025, .9975, 200)


def load_players(paths):
    """Weekly offensive lines. A game without a recorded stat line is absent, not a zero."""
    columns = ["player_id", "player_display_name", "position", "season", "week", "season_type", "game_id", "team", "opponent_team",
               "passing_yards", "attempts", "completions", "passing_tds", "rushing_yards", "carries", "receiving_yards", "receptions",
               "targets", "rushing_tds", "receiving_tds"]
    frame = pd.concat([pd.read_csv(path, usecols=columns, low_memory=False) for path in paths], ignore_index=True)
    frame["position"] = frame.position.replace({"FB": "RB", "HB": "RB"})
    frame = frame[frame.position.isin({"QB", "RB", "WR", "TE"}) & (frame.attempts + frame.carries + frame.targets).gt(0)].copy()
    frame["touchdowns"] = frame.rushing_tds + frame.receiving_tds
    for column in ("team", "opponent_team"):
        frame[column] = frame[column].map(normalize_team)
    if frame.duplicated(["player_id", "season", "week"]).any():
        raise ValueError("Duplicate player-week statistics")
    return frame.sort_values(["season", "week", "player_id"]).reset_index(drop=True)


class UsageHistory:
    """What each player and defense had done before a given week; nothing from the week itself."""
    def __init__(self, frame):
        self.players = {pid: rows for pid, rows in frame.groupby("player_id", sort=False)}
        self.allowed, self.starters = defaultdict(list), defaultdict(list)
        for (season, week, team, position), rows in frame.groupby(["season", "week", "opponent_team", "position"], sort=True):
            self.allowed[(season, team, position)].append((week, {stat: float(rows[stat].sum()) for stat in STATS}))
        self.league = {(season, position): (sorted(rows.week.unique()), {
            week: (float(part.groupby("opponent_team").ngroups), {stat: float(part[stat].sum()) for stat in STATS}) for week, part in rows.groupby("week")})
            for (season, position), rows in frame.groupby(["season", "position"])}
        for (season, team, week), rows in frame[frame.position.eq("QB")].groupby(["season", "team", "week"], sort=True):
            self.starters[(season, team)].append((week, rows.loc[rows.attempts.idxmax(), "player_id"]))

    def usual_qb(self, season, team, week):
        recent = [pid for w, pid in self.starters.get((season, team), []) if w < week][-4:]
        return max(set(recent), key=recent.count) if recent else None

    def baseline(self, pid, season, week):
        rows = self.players.get(pid)
        if rows is None:
            return None
        rows = rows[(rows.season.eq(season) & rows.week.lt(week)) | rows.season.eq(season - 1)]
        current = rows[rows.season.eq(season)]
        if len(current) < MIN_GAMES or week - current.week.iloc[-1] > 4:
            return None
        weights = DECAY ** np.arange(len(rows) - 1, -1, -1) * np.where(rows.season.eq(season), 1., PRIOR_SEASON)
        means = {stat: float((rows[stat].to_numpy(float) * weights).sum() / weights.sum()) for stat in STATS}
        # A handful of touchdowns says little; pull the rate toward a typical one for the player's workload.
        touches = float(((rows.carries * .028 + rows.receptions * .062).to_numpy(float) * weights).sum() / weights.sum())
        means["touchdowns"] = .4 * means["touchdowns"] + .6 * touches
        return means

    def opponent_factor(self, season, week, opponent, position, stat):
        """Defense's allowed total against this position relative to the league, shrunk toward average."""
        faced = [totals[stat] for w, totals in self.allowed.get((season, opponent, position), []) if w < week]
        weeks = self.league.get((season, position), ([], {}))[1]
        teams = sum(count for w, (count, _) in weeks.items() if w < week)
        if not teams or not faced:
            return 0.
        average = sum(totals[stat] for w, (_, totals) in weeks.items() if w < week) / teams
        return ((sum(faced) + 4 * average) / (len(faced) + 4)) / average - 1 if average > 0 else 0.


def factors(history, stat, pid, position, season, week, team, opponent, home, context):
    """Missing game context is neutral here and flagged by the caller; it is never recorded as measured."""
    margin, total, wind = context.get("margin"), context.get("total"), context.get("wind")
    qb = context.get("qb_id")
    usual = history.usual_qb(season, team, week)
    return {"opponent": history.opponent_factor(season, week, opponent, position, stat),
            "margin": (margin or 0.) / 10, "total": ((total if total is not None else 44.) - 44) / 10,
            "wind": max(0., (wind or 0.) - 12) / 10 if stat in PASS_GAME else 0.,
            "new_qb": float(position != "QB" and stat in PASS_GAME and bool(qb) and bool(usual) and qb != usual), "home": .5 if home else -.5}


def training_rows(frame, history, contexts, seasons):
    output = []
    for row in frame[frame.season.isin(seasons) & frame.week.ge(5)].itertuples():
        context = contexts.get((row.game_id, row.team))
        base = history.baseline(row.player_id, row.season, row.week) if context else None
        if not base:
            continue
        for stat, (_, positions, floor) in STATS.items():
            if row.position in positions and base[stat] >= floor:
                output.append({"stat": stat, "season": row.season, "week": row.week, "pid": row.player_id, "position": row.position,
                               "base": base[stat], "actual": float(getattr(row, stat)),
                               **factors(history, stat, row.player_id, row.position, row.season, row.week, row.team, row.opponent_team, context["home"], context)})
    return pd.DataFrame(output)


def fit(rows, alpha=60.):
    """Per-stat ridge on the ratio of actual to usual production, then its empirical spread by projection size."""
    model = {}
    for stat, part in rows.groupby("stat"):
        weight = part.base.to_numpy(float) / part.base.mean()
        x = np.column_stack([np.ones(len(part)), part[FACTORS].to_numpy(float)])
        y = part.actual.to_numpy(float) / part.base.to_numpy(float)
        penalty = np.eye(x.shape[1]) * alpha
        penalty[0, 0] = 1e-6
        beta = np.linalg.solve((x.T * weight) @ x + penalty, (x.T * weight) @ y)
        projected = part.base.to_numpy(float) * np.clip(x @ beta, .4, 1.8)
        edges = np.quantile(projected, [.25, .5, .75]).tolist()
        bins = np.searchsorted(edges, projected)
        ratios = part.actual.to_numpy(float) / projected
        model[stat] = {"beta": beta.tolist(), "edges": edges, "games": len(part),
                       "ratios": [np.quantile(ratios[bins == index], CUTS).round(4).tolist() for index in range(4)]}
    return model


def project(model, stat, base, values):
    beta = model[stat]["beta"]
    return base * min(1.8, max(.4, beta[0] + sum(b * values[name] for b, name in zip(beta[1:], FACTORS))))


def over_probability(model, stat, projected, line):
    """Chance of finishing above the line; whole-number lines can also push."""
    if stat == "touchdowns":
        return 1 - math.exp(-projected), 0.
    ratios = np.asarray(model[stat]["ratios"][int(np.searchsorted(model[stat]["edges"], projected))])
    outcomes = np.rint(ratios * projected)
    n = len(outcomes)
    push = float((outcomes == line).sum()) / n if float(line).is_integer() else 0.
    return (float((outcomes > line).sum()) + 1) / (n + 2), push


def calibration(model, rows, adjusted=True):
    """Synthetic half-point lines around each player's usual output, compared with the average hit rate."""
    records = []
    for row in rows.itertuples():
        values = {name: getattr(row, name) for name in FACTORS}
        projected = project(model, row.stat, row.base, values) if adjusted else row.base * model[row.stat]["beta"][0]
        for scale in ((1.,) if row.stat == "touchdowns" else (.6, .85, 1.1, 1.4)):
            line = .5 if row.stat == "touchdowns" else math.floor(row.base * scale) + .5
            records.append((row.stat, scale, over_probability(model, row.stat, projected, line)[0], float(row.actual > line)))
    frame = pd.DataFrame(records, columns=["stat", "scale", "p", "y"])
    frame["base"] = frame.groupby(["stat", "scale"]).y.transform("mean")
    p = frame.p.clip(1e-6, 1 - 1e-6)
    likely = frame.assign(side=np.maximum(frame.p, 1 - frame.p), hit=np.where(frame.p >= .5, frame.y, 1 - frame.y))
    buckets = likely.groupby(pd.cut(likely.side, [.5, .55, .6, .65, .7, .8, 1.], include_lowest=True), observed=True)
    return {"lines": len(frame), "brier": float(((frame.p - frame.y) ** 2).mean()), "rate_brier": float(((frame.base - frame.y) ** 2).mean()),
            "log_loss": float(-(frame.y * np.log(p) + (1 - frame.y) * np.log(1 - p)).mean()),
            "by_stat": {stat: float(((part.p - part.y) ** 2).mean()) for stat, part in frame.groupby("stat")},
            "favored_side": [{"range": str(key), "lines": len(part), "estimated": float(part.side.mean()), "hit": float(part.hit.mean())} for key, part in buckets]}
