"""Playoff elimination known before kickoff, from completed prior weeks only."""
from collections import Counter

DIVISIONS = {
    "AFC East": ("BUF", "MIA", "NE", "NYJ"), "AFC North": ("BAL", "CIN", "CLE", "PIT"),
    "AFC South": ("HOU", "IND", "JAX", "TEN"), "AFC West": ("DEN", "KC", "LAC", "LV"),
    "NFC East": ("DAL", "NYG", "PHI", "WSH"), "NFC North": ("CHI", "DET", "GB", "MIN"),
    "NFC South": ("ATL", "CAR", "NO", "TB"), "NFC West": ("ARI", "LAR", "SEA", "SF"),
}
DIVISION = {team: division for division, teams in DIVISIONS.items() for team in teams}
WILD_CARDS = 3


def eliminated_teams(schedule, season, week):
    """Teams that miss the playoffs even if they win every remaining game.

    Only strictly better current records count against a team, so a team that needs a tiebreaker stays alive.
    That makes this a certain but sometimes late flag: official elimination can come a week or more earlier.
    Games from this week on, and earlier games without a result, are treated as still winnable.
    """
    points, remaining = Counter(), Counter()
    for game in schedule:
        if game["season"] != season or game["week"] > 18:
            continue
        home, away = game["home_team"], game["away_team"]
        if game["week"] >= week or game.get("home_score") is None or game.get("away_score") is None:
            remaining.update((home, away))
        elif game["home_score"] == game["away_score"]:
            points.update({home: .5, away: .5})
        else:
            points[home if game["home_score"] > game["away_score"] else away] += 1
    result = set()
    for team, division in DIVISION.items():
        ceiling = points[team] + remaining[team]
        ahead = Counter(DIVISION[rival] for rival in DIVISION
                        if DIVISION[rival][:3] == division[:3] and points[rival] > ceiling)
        # One team ahead in each division may be its winner; the others must fill every wild card.
        if ahead[division] and sum(count - 1 for count in ahead.values() if count) >= WILD_CARDS:
            result.add(team)
    return result
