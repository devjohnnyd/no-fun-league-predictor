import unittest

import numpy as np
import pandas as pd

from scripts.evaluate_totals import measure, over_chance, schedule_frame


class EvaluateTotalsTests(unittest.TestCase):
    def rows(self, p):
        weeks = np.repeat(np.arange(1, 19), 16)
        over = np.tile([1, 0], len(weeks) // 2)
        return pd.DataFrame({"season": 2025, "week": weeks, "total_line": 44.5, "total": 44.5 + np.where(over, 3, -3), "p": p(over)})

    def test_a_coin_flip_fails_and_a_real_edge_passes(self):
        self.assertFalse(measure(self.rows(lambda over: np.full(len(over), .5)), 200)["passes"])
        self.assertTrue(measure(self.rows(lambda over: np.where(over, .6, .4)), 200)["passes"])
        self.assertFalse(measure(self.rows(lambda over: np.where(over, .4, .6)), 200)["passes"])

    def test_pushes_are_left_out(self):
        rows = self.rows(lambda over: np.where(over, .6, .4))
        rows.loc[:9, "total"] = 44.5
        self.assertEqual(measure(rows, 10)["games"], len(rows) - 10)

    def test_a_chance_leans_the_way_of_the_projection(self):
        residuals = np.arange(-10, 11.)
        self.assertEqual(over_chance(0, residuals), .5)
        self.assertGreater(over_chance(3, residuals), .5)

    def test_scoring_form_never_uses_the_same_week_or_later(self):
        base = {"game_type": "REG", "season": 2020, "home_team": "A", "away_team": "B", "total_line": 40., "home_score": 20., "away_score": 10., "roof": "dome",
                "temp": np.nan, "wind": np.nan, "div_game": 0, "home_rest": 7, "away_rest": 7}
        games = pd.DataFrame([{**base, "week": week, "game_id": str(week)} for week in range(1, 6)])
        before = schedule_frame(games)
        games.loc[3:, "home_score"] = 60.
        self.assertEqual(before.scoring_form[:4].tolist(), schedule_frame(games).scoring_form[:4].tolist())
        self.assertEqual(before.scoring_form.tolist()[:4], [0, 0, 0, -10])


if __name__ == "__main__":
    unittest.main()
