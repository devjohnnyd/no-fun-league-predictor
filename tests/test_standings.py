import copy
from pathlib import Path
import unittest

from nfl_predictor.engine import FeatureEngine
from nfl_predictor.standings import DIVISION, DIVISIONS, eliminated_teams
from nfl_predictor.storage import clean, read_json

ROOT = Path(__file__).resolve().parents[1]
# Actual playoff fields; a flagged team must never appear in one.
PLAYOFFS = {
    2022: "KC BUF CIN JAX LAC BAL MIA PHI SF MIN TB DAL NYG SEA",
    2023: "BAL BUF KC HOU CLE MIA PIT SF DAL DET TB PHI LAR GB",
    2024: "KC BUF BAL HOU LAC PIT DEN DET PHI TB LAR MIN WSH GB",
}


class StandingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = read_json(ROOT / "data/snapshots/dataset-v4-2026-11-16.json.gz")

    def test_divisions_cover_the_league(self):
        self.assertEqual(len(DIVISION), 32)
        self.assertEqual({len(teams) for teams in DIVISIONS.values()}, {4})
        self.assertEqual(set(DIVISION), {g["home_team"] for g in self.data["schedule"]})

    def test_no_playoff_team_was_ever_flagged(self):
        for season, field in PLAYOFFS.items():
            out = eliminated_teams(self.data["schedule"], season, 18)
            self.assertFalse(out & set(field.split()), season)
            self.assertGreater(len(out), 8, season)

    def test_elimination_is_permanent_and_never_early_in_the_season(self):
        for season in (2022, 2023, 2024, 2025):
            earlier = set()
            for week in range(1, 19):
                current = eliminated_teams(self.data["schedule"], season, week)
                self.assertLessEqual(earlier, current)
                earlier = current
            self.assertEqual(eliminated_teams(self.data["schedule"], season, 9), set())

    def test_this_week_and_later_results_cannot_change_the_flag(self):
        changed = copy.deepcopy(self.data["schedule"])
        for game in changed:
            if (game["season"], game["week"]) >= (2024, 16):
                game["home_score"], game["away_score"] = 0, 99
        self.assertEqual(eliminated_teams(self.data["schedule"], 2024, 16), eliminated_teams(changed, 2024, 16))

    def test_a_tie_for_the_last_place_keeps_a_team_alive(self):
        # NYJ can still reach 1 win; its rivals sit exactly there, so tiebreakers decide.
        def results(wins):
            schedule = [{"season": 2024, "week": 17, "home_team": "NYJ", "away_team": "DAL"}]
            for team in ("BUF", "MIA", "NE", "BAL", "CIN", "HOU", "KC"):
                schedule += [{"season": 2024, "week": n + 1, "home_team": team, "away_team": "DAL", "home_score": 9, "away_score": 0} for n in range(wins)]
            return schedule
        self.assertNotIn("NYJ", eliminated_teams(results(1), 2024, 17))
        self.assertIn("NYJ", eliminated_teams(results(2), 2024, 17))

    def test_features_carry_the_flag_and_its_duration(self):
        engine = FeatureEngine(self.data)
        out = eliminated_teams(self.data["schedule"], 2024, 17)
        game = next(g for g in self.data["schedule"] if g["season"] == 2024 and g["week"] == 17 and (g["home_team"] in out) != (g["away_team"] in out))
        features, detail = engine.features(game)
        self.assertEqual(clean(features)["eliminated_diff"], 1 if game["home_team"] in out else -1)
        self.assertGreaterEqual(abs(features["eliminated_weeks_diff"]), 1)
        self.assertNotEqual(detail["home_elimination"]["eliminated"], detail["away_elimination"]["eliminated"])


if __name__ == "__main__":
    unittest.main()
