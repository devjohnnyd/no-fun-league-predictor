"""Regressions found by running the whole product end to end."""
import copy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from nfl_predictor.dataset import replace_season
from nfl_predictor.engine import FeatureEngine
from nfl_predictor.live import team_context
from nfl_predictor.market import aligned_consensus, espn_quotes
from nfl_predictor.server import DashboardHandler, WeekFeed, current_week
from nfl_predictor.storage import read_json
from nfl_predictor.tracking import score_batch

ROOT = Path(__file__).resolve().parents[1]


class EndToEndReviewTests(unittest.TestCase):
    def test_forced_refresh_works_right_after_boot(self):
        batch = read_json(ROOT / "archive/session-2026-11-10/enhanced/model.json")
        manifest = read_json(ROOT / "data/snapshots/week10-results-2026-11-16T0155Z.json")
        feed = WeekFeed(2026, 10, read_json(ROOT / "data/snapshots/venues-v4-2026-11-15.json"), [batch])
        with patch("nfl_predictor.server.fetch_week", return_value=manifest) as fetch, \
                patch("nfl_predictor.server.time.monotonic", return_value=5.):
            feed.get()
            feed.get()
            self.assertEqual(fetch.call_count, 1)
            feed.updated = 0
            feed.get()
            self.assertEqual(fetch.call_count, 2)

    def test_reserve_list_starters_are_never_projected(self):
        engine = SimpleNamespace(espn_ids={"1": "00-1", "2": "00-2"}, players={"00-1": {}, "00-2": {}})
        for status in ("Injured Reserve", "Physically Unable to Perform", "Non-Football Injury"):
            depth = {"depthchart": [{"positions": {"qb": {"athletes": [
                {"id": "1", "displayName": "Starter", "injuries": [{"status": status, "date": "2026-11-01T00:00Z"}]},
                {"id": "2", "displayName": "Backup"}]}}}]}
            context = team_context(engine, "KC", depth, {"injuries": []}, datetime(2026, 11, 16, tzinfo=timezone.utc))
            self.assertEqual(context["qb_name"], "Backup", status)

    def test_reserve_receivers_leave_skill_quality_measured(self):
        engine = FeatureEngine(read_json(ROOT / "data/snapshots/dataset-v4-2026-11-16.json.gz"))
        pid = next(pid for pid, role in engine.recent_roles("KC", 2026, 10).items() if role["position"] == "WR")
        row = {"pid": pid, "position": "WR", "status": "Injured Reserve"}
        self.assertEqual(engine.injuries_state("KC", 2026, 10, [row])["skill_quality_loss"], 0.)

    def test_even_money_and_null_provider_fields(self):
        game = {"event_id": "1", "kickoff": "2026-12-25T00:00Z"}
        receipt = {"retrieved_at": "2026-12-22T00:00:00Z", "url": "https://example.test"}
        summary = {"pickcenter": [{"provider": None, "homeTeamOdds": None, "moneyline": None},
                                  {"provider": {"name": "Book"}, "homeTeamOdds": {"moneyLine": "EVEN"}, "awayTeamOdds": {"moneyLine": "−120"}}]}
        quotes = espn_quotes(summary, game, receipt)
        self.assertEqual([(q["home_price"], q["away_price"]) for q in quotes], [(100., -120.)])
        self.assertEqual(aligned_consensus(quotes, "2026-12-22T00:01:00Z", game["kickoff"])["status"], "ok")

    def test_tuesday_finale_rolls_over_the_next_morning(self):
        dataset = {"schedule": [{"season": 2026, "week": week, "gameday": day, "gametime": "20:15"}
                                for week, day in ((1, "2026-12-15"), (2, "2026-12-20"))]}
        self.assertEqual(current_week(dataset, 2026, datetime(2026, 12, 16, 10, 59, tzinfo=timezone.utc)), 1)
        self.assertEqual(current_week(dataset, 2026, datetime(2026, 12, 16, 11, tzinfo=timezone.utc)), 2)

    def test_date_only_forecast_cannot_claim_a_same_day_night_game(self):
        batch = {"as_of": "2026-11-16", "forecast": [{"espn_id": "1", "home": "BAL", "away": "LAC", "home_probability": .6, "pick": "BAL"}]}
        # 8:15 PM Eastern on November 16 is already November 17 in UTC.
        results = {"retrieved_at": "2026-11-17T06:00:00Z", "games": [{"event_id": "1", "home": "BAL", "away": "LAC",
                   "kickoff": "2026-11-17T01:15Z", "completed": True, "home_score": 20, "away_score": 10}]}
        with self.assertRaisesRegex(ValueError, "Date-only"):
            score_batch(batch, results)
        self.assertEqual(score_batch({**batch, "as_of": "2026-11-15"}, results)["metrics"]["correct"], 1)

    def test_repeated_season_refreshes_do_not_accumulate(self):
        rows = {key: [] for key in ("schedule", "team_games", "qb_games", "snaps", "injuries", "ngs", "kicks", "players")}
        historical = {**rows, "created_at": "1", "sources": [{"file": "base"}], "quality": {"base": True}}
        for day in ("2", "3", "4"):
            before = copy.deepcopy(historical)
            current = {**rows, "created_at": day, "sources": [{"file": day}], "quality": {"day": day}}
            result = replace_season(historical, current, 2026)
            self.assertEqual(historical, before)
            historical = result
        self.assertEqual(historical["sources"], [{"file": "base"}, {"file": "4"}])
        self.assertEqual(historical["quality"]["historical"], {"base": True})

    def post(self, origin):
        handler = DashboardHandler.__new__(DashboardHandler)
        handler.path, handler.headers = "/api/refresh", {"Host": "picks.test", "Origin": origin, "Content-Length": "11"}
        handler.rfile = SimpleNamespace(read=lambda length: b'{"week":16}')
        handler.feed, handler.send_error, handler.send_json = Mock(), Mock(), Mock()
        handler.do_POST()
        return handler

    def test_https_proxy_origin_is_accepted_and_other_sites_are_not(self):
        for origin in ("https://picks.test", "http://picks.test"):
            self.assertEqual(self.post(origin).send_json.call_args.args[1], 202)
        for origin in ("https://evil.test", "null", "https://picks.test.evil.test"):
            handler = self.post(origin)
            handler.send_error.assert_called_once_with(403)
            handler.feed.refresh.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
