import unittest

from nfl_predictor.parlay import propositions, review, review_feed, settle

SPREAD = {"kind": "spread", "numbers": [1, 2], "favorite": "BAL", "underdog": "CLE", "home": "BAL", "line": 3}
ROAD = {"kind": "spread", "numbers": [3, 4], "favorite": "HOU", "underdog": "PHI", "home": "PHI", "line": 7}
TOTAL = {"kind": "total", "numbers": [5, 6], "home": "BAL", "away": "CLE", "line": 43}


def game(event, home, away, hs=None, aws=None):
    return {"event_id": event, "home": home, "away": away, "kickoff": "2026-12-27T18:00Z", "completed": hs is not None,
            "home_score": hs, "away_score": aws}


class ParlayTests(unittest.TestCase):
    def setUp(self):
        self.games = [game("1", "BAL", "CLE", 23, 20), game("2", "PHI", "HOU", 13, 17)]
        self.card = {"rows": [SPREAD, ROAD, TOTAL], "ties_lose": True, "minimum_picks": 1}

    def test_reads_a_saved_week_feed_and_rejects_another_week(self):
        rows = [{"eventId": g["event_id"], "homeCode": g["home"], "awayCode": g["away"], "kickoff": g["kickoff"], "state": "post",
                 "homeScore": g["home_score"], "awayScore": g["away_score"]} for g in self.games]
        feed = {"period": {"season": 2026, "week": 16}, "queries": {"matchups": {"rows": rows}}}
        self.assertEqual(review_feed({**self.card, "season": 2026, "week": 16, "picks": [1]}, feed)["status"], "Lost")
        with self.assertRaisesRegex(ValueError, "different season or week"):
            review_feed({**self.card, "season": 2026, "week": 17}, feed)

    def results(self, **changes):
        return {r["number"]: r["result"] for r in review({**self.card, "picks": [1, 2, 3, 4, 5, 6], **changes}, self.games, {})["picks"]}

    def test_exact_line_loses_for_both_sides_when_ties_lose(self):
        self.assertEqual(self.results(), {1: "Lost", 2: "Lost", 3: "Lost", 4: "Won", 5: "Lost", 6: "Lost"})

    def test_exact_line_is_a_push_on_an_ordinary_card(self):
        self.assertEqual(self.results(ties_lose=False)[1], "Push")
        self.assertEqual(self.results(ties_lose=False)[5], "Push")

    def test_favorite_lays_and_underdog_gets_points_at_either_site(self):
        lines = {p["number"]: (p["side"], p["line"]) for p in propositions(self.card)}
        self.assertEqual(lines[3], ("HOU", -7.))
        self.assertEqual(lines[4], ("PHI", 7.))
        self.assertEqual(settle(propositions(self.card)[2], game("2", "PHI", "HOU", 10, 20), True), "Won")

    def test_card_status_needs_every_pick_and_the_minimum(self):
        self.assertEqual(review({**self.card, "picks": [4]}, self.games, {})["status"], "Won")
        self.assertEqual(review({**self.card, "picks": [3, 4]}, self.games, {})["status"], "Lost")
        self.assertEqual(review({**self.card, "picks": [4], "minimum_picks": 15}, self.games, {})["status"], "Void")
        self.assertEqual(review({**self.card, "picks": []}, self.games, {})["status"], "No picks recorded")
        pending = [self.games[0], game("2", "PHI", "HOU")]
        self.assertEqual(review({**self.card, "picks": [4]}, pending, {})["status"], "Pending")

    def test_tie_probability_counts_against_a_ties_lose_pick(self):
        forecast = {"1": {"issued_at": "2026-12-27T12:00:00+00:00", "spread_projection": {"margin_samples": [3, 3, 7, 10, -4, 0]}}}
        strict = review(self.card, self.games, forecast)["model"][0]["chance"]
        ordinary = review({**self.card, "ties_lose": False}, self.games, forecast)["model"][0]["chance"]
        self.assertLess(strict, ordinary)

    def test_rejects_backdated_forecasts_unknown_numbers_and_wrong_games(self):
        with self.assertRaises(ValueError):
            review(self.card, self.games, {"1": {"issued_at": "2026-12-27T19:00:00+00:00"}})
        with self.assertRaises(ValueError):
            review({**self.card, "picks": [99]}, self.games, {})
        with self.assertRaises(ValueError):
            review(self.card, self.games[:1], {})
        with self.assertRaises(ValueError):
            propositions({"rows": [SPREAD, SPREAD]})


if __name__ == "__main__":
    unittest.main()
