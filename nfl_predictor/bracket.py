"""Playoff bracket chances: simulate what is left, using the same winner model as the game cards.

Until the regular season ends the field is projected with simplified tiebreakers (head-to-head, division and conference
records, then a coin flip). Simulated seasons that contradict an official clinch or elimination are discarded. Once Week 18
is complete the official seeds are used as published.
"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import random

import pandas as pd

from .engine import FeatureEngine
from .features import normalize_team
from .research import model_probabilities
from .standings import DIVISION
from .weeks import LAST_REGULAR, LAST_WEEK, dataset_for, is_playoff

STANDINGS = "https://site.api.espn.com/apis/v2/sports/football/nfl/standings?season={}"
STAGES = ("playoffs", "divisional", "conference", "superBowl", "champion")
RUNS = 10000


def conference(team):
    return DIVISION[team][:3]


def official_standings(payload, season):
    """Published seed and clinch letter for every team; a partial table is an error, not a guess."""
    result = {}
    for group in payload.get("children", []):
        if group.get("standings", {}).get("season") not in (None, season):
            raise ValueError("Standings are for a different season")
        for entry in group["standings"]["entries"]:
            stats = {s["name"]: s for s in entry["stats"]}
            result[normalize_team(entry["team"]["abbreviation"])] = {"seed": int(stats["playoffSeed"]["value"]), "clinched": stats.get("clincher", {}).get("displayValue")}
    if set(result) != set(DIVISION):
        raise ValueError("Standings do not list all 32 teams")
    return result


class Season:
    """Win totals and head-to-head results as simulated games are added."""
    def __init__(self, games):
        self.total, self.division, self.league = Counter(), Counter(), Counter()
        self.versus = Counter()
        for home, away, points in games:
            self.add(home, away, points)

    def add(self, home, away, points):
        """`points` is 1 for a home win, 0 for an away win and one half for a tie."""
        for team, other, value in ((home, away, points), (away, home, 1 - points)):
            self.total[team] += value
            self.versus[(team, other)] += value
            if conference(team) == conference(other):
                self.league[team] += value
            if DIVISION[team] == DIVISION[other]:
                self.division[team] += value

    def copy(self):
        other = Season(())
        other.total, other.division, other.league, other.versus = (Counter(c) for c in (self.total, self.division, self.league, self.versus))
        return other

    def order(self, teams, rng, within_division):
        """Best first. Head-to-head compares tied teams only with each other."""
        tied = defaultdict(list)
        for team in teams:
            tied[self.total[team]].append(team)
        def key(team):
            group = tied[self.total[team]]
            between = sum(self.versus[(team, other)] - self.versus[(other, team)] for other in group if other != team) if within_division or len(group) == 2 else 0
            return (self.total[team], between, self.division[team] if within_division else 0, self.league[team], rng.random())
        return sorted(teams, key=key, reverse=True)

    def seeds(self, rng):
        result = {}
        for league in ("AFC", "NFC"):
            divisions = defaultdict(list)
            for team, division in DIVISION.items():
                if division.startswith(league):
                    divisions[division].append(team)
            ranked = [self.order(teams, rng, True) for teams in divisions.values()]
            winners = self.order([teams[0] for teams in ranked], rng, False)
            others = self.order([team for teams in ranked for team in teams[1:]], rng, False)
            result[league] = winners + others[:3]
        return result


# ESPN's letters: playoff berth, wild card, division, and division with the first-round bye.
CLINCHED = {"x": range(1, 8), "y": range(5, 8), "z": range(1, 5), "*": range(1, 2)}


def agrees(seeds, official):
    field = {team: place for league in seeds.values() for place, team in enumerate(league, 1)}
    for team, row in official.items():
        if row["clinched"] == "e" and team in field:
            return False
        if row["clinched"] in CLINCHED and field.get(team) not in CLINCHED[row["clinched"]]:
            return False
    return True


def play_out(seeds, winner):
    """Reseeded bracket. `winner(week, home, away, bye)` returns the team that advances. The top seed skips the first round."""
    reached = {"playoffs": [team for league in seeds.values() for team in league], "divisional": [], "conference": [], "superBowl": []}
    champions = []
    for league in ("AFC", "NFC"):
        teams = seeds[league]
        place = {team: index for index, team in enumerate(teams)}
        alive = [teams[0]] + [winner(19, teams[a], teams[b], False) for a, b in ((1, 6), (2, 5), (3, 4))]
        alive.sort(key=place.get)
        reached["divisional"] += alive
        final = sorted([winner(20, alive[0], alive[3], True), winner(20, alive[1], alive[2], False)], key=place.get)
        reached["conference"] += final
        champions.append(winner(21, *final, False))
    reached["superBowl"] = champions
    reached["champion"] = [winner(22, *champions, False)]
    return reached


def usual_quarterbacks(engine, season):
    """Most dropbacks over each team's last four games; one rested week does not change the starter."""
    result = {}
    for team in DIVISION:
        usage = Counter()
        for row in [r for r in engine.history(team, season, LAST_WEEK + 1) if r["season"] == season][-4:]:
            for quarterback in engine.qbs_by_game_team[(row["game_id"], team)]:
                usage[quarterback["pid"]] += quarterback["db"]
        if not usage:
            raise ValueError(f"No quarterback history for {team}")
        result[team] = usage.most_common(1)[0][0]
    return result


class Matchups:
    """Home-win chances. A released forecast for the actual game is used first; other pairings are estimated the same way."""
    def __init__(self, dataset, venues, model, season, forecasts):
        self.engine, self.model, self.season = FeatureEngine(dataset, venues), model, season
        self.quarterbacks = usual_quarterbacks(self.engine, season)
        self.released = {(row["week"], row["home"], row["away"]): row["home_probability"] for row in forecasts}
        self.coaches, self.cache = {}, {}
        for game in sorted(dataset["schedule"], key=lambda g: (g["season"], g["week"])):
            if game["season"] == season and game.get("home_score") is not None:
                self.coaches.update({game["home_team"]: game["home_coach"], game["away_team"]: game["away_coach"]})

    def home_chance(self, week, home, away, bye=False):
        key = week, home, away, bye
        if key not in self.cache:
            released, reversed_pairing = self.released.get((week, home, away)), self.released.get((week, away, home))
            if released is not None:
                chance = released
            elif week != LAST_WEEK:
                chance = self.estimate(week, home, away, bye)
            elif reversed_pairing is not None:
                chance = 1 - reversed_pairing
            else:
                # The Super Bowl's home team is only a label, so neither conference may gain from being listed first.
                chance = (self.estimate(week, home, away, bye) + 1 - self.estimate(week, away, home, bye)) / 2
            self.cache[key] = chance
        return self.cache[key]

    def estimate(self, week, home, away, bye):
        row = {"game_id": f"{self.season}_{LAST_WEEK}_{away}_{home}_projected", "season": self.season, "week": LAST_WEEK + 1, "home_team": home, "away_team": away,
               "home_qb_id": self.quarterbacks[home], "away_qb_id": self.quarterbacks[away], "home_coach": self.coaches.get(home), "away_coach": self.coaches.get(away),
               "home_rest": 14 if bye else 7, "away_rest": 7, "location": "Neutral" if week == LAST_WEEK else "Home", "roof": None}
        return float(model_probabilities(self.model, pd.DataFrame([self.engine.features(row)[0]]))[0])


def simulate(season, dataset, matchups, official, runs=RUNS, seed=20):
    """Each team's share of simulated seasons reaching every stage."""
    rng = random.Random(seed)
    games = [g for g in dataset["schedule"] if g["season"] == season]
    regular = [g for g in games if g["week"] <= LAST_REGULAR]
    points = lambda g: .5 if g["home_score"] == g["away_score"] else float(g["home_score"] > g["away_score"])
    base = Season([(g["home_team"], g["away_team"], points(g)) for g in regular if g.get("home_score") is not None])
    remaining = [(g["home_team"], g["away_team"], matchups.home_chance(g["week"], g["home_team"], g["away_team"])) for g in regular if g.get("home_score") is None]
    finished = {(g["week"], frozenset((g["home_team"], g["away_team"]))): g["home_team"] if points(g) else g["away_team"]
                for g in games if is_playoff(g["week"]) and g.get("home_score") is not None}
    fixed = None
    if not remaining:
        fixed = {league: sorted((t for t in official if conference(t) == league and official[t]["seed"] <= 7), key=lambda t: official[t]["seed"]) for league in ("AFC", "NFC")}
        if any([official[t]["seed"] for t in teams] != list(range(1, 8)) for teams in fixed.values()):
            raise ValueError("Official playoff seeds are incomplete")

    def winner(week, home, away, bye):
        known = finished.get((week, frozenset((home, away))))
        return known or (home if rng.random() < matchups.home_chance(week, home, away, bye) else away)
    counts, places, accepted, tried = defaultdict(Counter), defaultdict(Counter), 0, 0
    while accepted < runs:
        tried += 1
        if tried > runs * 5:
            raise ValueError("Simulated standings disagree with the official clinches")
        seeds = fixed
        if not fixed:
            table = base.copy()
            for home, away, chance in remaining:
                table.add(home, away, float(rng.random() < chance))
            seeds = table.seeds(rng)
            if not agrees(seeds, official):
                continue
        accepted += 1
        for league in seeds.values():
            for place, team in enumerate(league, 1):
                places[team][place] += 1
        for stage, teams in play_out(seeds, winner).items():
            counts[stage].update(teams)
    teams = [{"team": team, "league": conference(team), "seed": official[team]["seed"], "clinched": official[team]["clinched"],
              "likelySeed": places[team].most_common(1)[0][0], **{stage: counts[stage][team] / runs for stage in STAGES}} for team in places]
    teams.sort(key=lambda t: (-t["champion"], -t["superBowl"], -t["playoffs"], t["team"]))
    return {"teams": teams, "runs": runs, "kept": accepted / tried, "seedsFinal": fixed is not None, "remainingRegularGames": len(remaining)}


def build(dataset, venues, model, season, batches, get):
    """Everything needed for the page, with its sources and time."""
    merged = dataset_for(dataset, season, LAST_WEEK)
    content = get(STANDINGS.format(season))
    released = {}
    for batch in batches:
        if batch.get("season") == season and batch.get("issued_at"):
            for row in batch["forecast"]:
                released[str(row["espn_id"])] = {**row, "week": batch["week"]}
    matchups = Matchups(merged, venues, model, season, released.values())
    result = simulate(season, merged, matchups, official_standings(json.loads(content), season))
    return {**result, "season": season, "updatedAt": datetime.now(timezone.utc).isoformat(), "status": "experimental",
            "source": {"url": STANDINGS.format(season)}, "through": max((g["week"] for g in merged["schedule"] if g["season"] == season and g.get("home_score") is not None), default=0)}
