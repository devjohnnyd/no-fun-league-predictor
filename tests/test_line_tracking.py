from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import copy
from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from nfl_predictor.market_collection import upkeep_weeks
from nfl_predictor.line_tracking import OBSERVATION_COLUMNS, LineTracker, WeekHistory
from nfl_predictor.sources import scoreboard_quotes


class LineTrackingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = LineTracker(Path(self.temp.name) / "lines.sqlite3")
        self.game = {"event_id": "1", "home": "BAL", "away": "LAC", "state": "pre", "completed": False,
                     "kickoff": "2026-11-17T01:15:00Z", "total_quotes": [{"line": 42.5, "book": "Book A", "book_id": "A"}]}
        self.row = {"eventId": "1", "homeCode": "BAL", "awayCode": "LAC", "season": 2026, "week": 10,
                    "homeScore": None, "awayScore": None, "totalProjection": None, "forecastIssuedAt": None}
        self.batch = {"issued_at": "2026-11-16T12:00:00Z", "forecast": [{"espn_id": "1", "home": "BAL", "away": "LAC",
                       "total_projection": {"projected_total": 44., "interval_80": [40, 48], "total_samples": [43, 44, 45]}}]}

    def observe(self, at="2026-11-16T13:00:00Z", batches=None, market="marketTotal"):
        payload = {"queries": {"matchups": {"rows": [copy.deepcopy(self.row)]}}}
        manifest = {"retrieved_at": at, "games": [self.game], "scoreboard_source": {"url": "https://example.test/scores", "sha256": "abc"}}
        return self.store.enrich(payload, manifest, [self.batch] if batches is None else batches,
                                 now=datetime.fromisoformat(at.replace("Z", "+00:00")))["queries"]["matchups"]["rows"][0][market]

    def test_movement_and_new_analysis_do_not_rewrite_original_pick(self):
        first = self.observe()
        self.assertEqual(first["originalPick"]["lean"], "Over")
        self.game["total_quotes"][0]["line"] = 45.5
        latest = self.observe("2026-11-16T14:00:00Z")
        self.assertEqual(latest["movement"], 3)
        self.assertEqual(latest["analysis"]["lean"], "Under")
        self.assertEqual(latest["originalPick"]["lean"], "Over")
        self.assertEqual(latest["originalLine"], 42.5)
        self.assertEqual(len(latest["history"]), 2)

    def test_unchanged_background_checks_are_retained_but_do_not_bloat_visible_history(self):
        self.observe()
        self.observe("2026-11-16T13:05:00Z")
        latest = self.observe("2026-11-16T13:10:00Z")
        self.assertEqual(len(self.store.export_rows()),3)
        self.assertEqual(latest["historyObservationCount"],3)
        self.assertEqual([row["observed_at"] for row in latest["history"]],["2026-11-16T13:00:00Z","2026-11-16T13:10:00Z"])
        self.assertEqual(latest["originalIssuedAt"],"2026-11-16T13:00:00Z")

    def test_repeat_refreshes_read_only_new_rows(self):
        for minute in range(10, 40):
            self.observe(f"2026-11-16T13:{minute}:00Z")
        read, original = [], WeekHistory.rows
        with mock.patch.object(WeekHistory, "rows", lambda view, db, after: read.append(original(view, db, after)) or read[-1]):
            latest = self.observe("2026-11-16T13:40:00Z")
        self.assertEqual(sum(map(len, read)), 1)
        self.assertEqual(latest["historyObservationCount"], 31)
        restarted = LineTracker(self.store.path)
        self.store, before = restarted, latest
        self.assertEqual(self.observe("2026-11-16T13:40:00Z"), before)

    def test_local_copy_gives_the_same_history_and_later_rows_come_from_the_ledger(self):
        for minute in (10, 11, 12):
            self.observe(f"2026-11-16T13:{minute}:00Z")
        warmed, plain = LineTracker(self.store.path), LineTracker(self.store.path)
        warmed.copy_locally()
        self.store = plain
        self.observe("2026-11-16T13:13:00Z")
        read, original = [], WeekHistory.rows
        with mock.patch.object(WeekHistory, "rows", lambda view, db, after: read.append(original(view, db, after)) or read[-1]):
            self.store = warmed
            latest = self.observe("2026-11-16T13:14:00Z")
        # Per market: the first three from the copy, then only the two newer ones from the ledger.
        self.assertEqual({len(rows) for rows in read if rows}, {3, 2})
        self.store = LineTracker(self.store.path)
        self.assertEqual(self.observe("2026-11-16T13:14:00Z"), latest)
        self.assertEqual(latest["historyObservationCount"], 5)
        self.assertEqual(warmed.original_selections(2026), plain.original_selections(2026))

    def restart(self):
        self.store = LineTracker(self.store.path)
        return self.store

    def test_saved_views_restart_with_the_same_history_reading_only_new_rows(self):
        for minute in range(10, 20):
            self.observe(f"2026-11-16T13:{minute}:00Z")
        self.store.original_selections(2026)
        self.store.save_views()
        self.restart()
        self.observe("2026-11-16T13:20:00Z")
        self.restart().load_views()
        read, original = [], WeekHistory.rows
        with mock.patch.object(WeekHistory, "rows", lambda view, db, after: read.append(original(view, db, after)) or read[-1]):
            restored = self.observe("2026-11-16T13:21:00Z")
        self.assertEqual(sum(map(len, read)), 2)
        selections = self.store.original_selections(2026)
        self.restart()
        self.assertEqual(self.observe("2026-11-16T13:21:00Z"), restored)
        self.assertEqual(restored["historyObservationCount"], 12)
        self.assertEqual(self.store.original_selections(2026), selections)

    def test_saved_views_from_another_ledger_or_a_damaged_file_are_ignored(self):
        self.observe("2026-11-16T13:00:00Z")
        self.store.original_selections(2026)
        self.store.save_views()
        saved = json.loads(self.store.views_path.read_text())
        for item in (*saved["weeks"], *saved["selections"]):
            item["marker"] = "0" * 64
        self.store.views_path.write_text(json.dumps(saved))
        self.restart().load_views()
        self.assertEqual((self.store.histories, self.store.selections), ({}, {}))
        self.store.views_path.write_text("{")
        with self.assertLogs("nfl_predictor.line_tracking", level="ERROR"):
            self.store.prepare(2026, 10)
        self.assertEqual(self.observe("2026-11-16T13:01:00Z")["historyObservationCount"], 2)

    def test_upkeep_fills_unopened_weeks_and_saves_them(self):
        self.observe("2026-11-16T13:00:00Z")
        expected = self.observe("2026-11-16T13:00:00Z")
        season, week = next((season, week) for _, season, week in self.store.histories)
        self.restart().maintain(season, [week, week - 1])
        self.assertTrue(self.store.views_path.is_file())
        self.restart().load_views()
        self.assertIsNotNone(self.store.history("observations", season, week).through)
        self.assertEqual(self.observe("2026-11-16T13:00:00Z"), expected)

    def test_quotes_added_during_a_save_stay_out_of_the_saved_file(self):
        self.observe("2026-11-16T13:00:00Z")
        dumped, original = [], json.dumps
        def slow_dumps(value, **options):
            if isinstance(value, dict) and "weeks" in value and not dumped:
                dumped.append(True)
                self.game["total_quotes"].append({"line": 43.5, "book": "Book B", "book_id": "B"})
                self.observe("2026-11-16T13:01:00Z")
            return original(value, **options)
        with mock.patch("nfl_predictor.line_tracking.json.dumps", slow_dumps):
            self.store.save_views()
        self.assertTrue(dumped)
        saved = next(item for item in json.loads(self.store.views_path.read_text())["weeks"] if item["table"] == "observations")
        game = saved["games"]["1"]
        self.assertEqual((game["count"], list(game["first"]), list(game["last"]), len(game["changed"])), (1, ["A"], ["A"], 1))
        self.restart().load_views()
        restored = self.observe("2026-11-16T13:02:00Z")
        self.restart()
        self.assertEqual(self.observe("2026-11-16T13:02:00Z"), restored)
        self.assertEqual(restored["historyObservationCount"], 5)

    def test_upkeep_prepares_upcoming_weeks_so_a_restart_reads_none_of_their_lines(self):
        base = {**dict.fromkeys(OBSERVATION_COLUMNS), "season": 2026, "event": "9", "home": "BAL", "away": "LAC", "book": "A", "book_id": "A", "line": 40.0}
        self.store.import_rows([{**base, "week": week, "observed_at": f"2026-12-28T0{hour}:00:00Z"} for week in (16, 17) for hour in range(5)])

        def rows_read_for_week_17(weeks):
            self.store.views_path.unlink(missing_ok=True)
            tracker = LineTracker(self.store.path)
            for _ in weeks:
                tracker.maintain(2026, weeks, every=0)
            started = LineTracker(self.store.path)
            started.load_views()
            read, original = [], WeekHistory.rows
            view = started.history("observations", 2026, 17)
            with mock.patch.object(WeekHistory, "rows", lambda view, db, after: read.append(original(view, db, after)) or read[-1]), sqlite3.connect(started.path) as db:
                db.row_factory = sqlite3.Row
                view.read(db)
            return sum(map(len, read)), view.games["9"].count
        self.assertEqual(rows_read_for_week_17([16, 15]), (5, 5))  # The earlier order: a restart reads next week from the slow ledger.
        self.assertEqual(rows_read_for_week_17(upkeep_weeks(16)), (0, 5))
        self.assertEqual(upkeep_weeks(16)[:4], [16, 17, 18, 19])
        self.assertEqual(sorted(upkeep_weeks(16)), list(range(1, 23)))

    def test_failed_upkeep_rests_before_trying_again(self):
        self.observe()
        with mock.patch.object(self.store, "save_views", side_effect=OSError("disk full")) as save:
            with self.assertRaises(OSError):
                self.store.maintain(2026, [10])
            self.store.maintain(2026, [10])
            self.assertEqual(save.call_count, 1)
        self.store.retry_at = 0.
        self.store.maintain(2026, [10])
        self.assertTrue(self.store.views_path.is_file())

    def test_the_local_copy_is_made_once_and_never_replaced(self):
        self.observe()
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: self.store.copy_locally(), range(4)))
        first = self.store.copy_directory
        self.store.copy_locally()
        self.assertIs(self.store.copy_directory, first)
        with closing(self.store.connect_copy()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 1)

    def test_out_of_order_rows_after_a_local_copy_still_rebuild(self):
        self.observe("2026-11-16T13:00:00Z")
        self.store = LineTracker(self.store.path)
        self.store.copy_locally()
        self.store.import_rows([{**self.store.export_rows()[0], "line": 40.5, "observed_at": "2026-11-16T12:30:00Z"}])
        self.assertEqual(self.observe("2026-11-16T13:10:00Z")["firstObservedLine"], 40.5)
        self.assertEqual(self.store.original_selections(2026)[0]["line"], 40.5)

    def test_an_older_week_does_not_rescan_later_weeks(self):
        self.observe("2026-11-16T13:00:00Z")
        base = {**dict.fromkeys(OBSERVATION_COLUMNS), "season": 2026, "week": 18, "event": "9", "home": "BAL", "away": "LAC", "book": "A", "book_id": "A", "line": 40.0}
        self.store.import_rows([{**base, "observed_at": f"2026-12-30T0{hour}:00:00Z"} for hour in range(5)])
        self.observe("2026-11-16T13:01:00Z")
        view = next(v for (table, _, week), v in self.store.histories.items() if table == "observations" and week != 18)
        with sqlite3.connect(self.store.path) as db:
            self.assertEqual(view.through, db.execute("SELECT MAX(rowid) FROM observations").fetchone()[0])

    def test_rows_imported_out_of_order_rebuild_the_first_line(self):
        self.assertEqual(self.observe("2026-11-16T13:00:00Z")["firstObservedLine"], 42.5)
        self.assertEqual(self.store.original_selections(2026)[0]["line"], 42.5)
        earlier = {**self.store.export_rows()[0], "line": 40.5, "observed_at": "2026-11-16T12:30:00Z"}
        self.store.import_rows([earlier])
        latest = self.observe("2026-11-16T13:10:00Z")
        self.assertEqual((latest["firstObservedLine"], latest["originalLine"], latest["historyObservationCount"]), (40.5, 40.5, 3))
        self.assertEqual(self.store.original_selections(2026)[0]["line"], 40.5)

    def test_season_selections_prefer_directional_then_analyzed_then_first(self):
        base = {**dict.fromkeys(OBSERVATION_COLUMNS), "season": 2026, "week": 10, "home": "BAL", "away": "LAC", "book": "A", "book_id": "A"}
        rows = [("1", 1, None), ("1", 2, "No lean"), ("1", 3, "Over"), ("1", 4, "Under"), ("2", 1, None), ("2", 2, "No lean"), ("2", 3, "No lean"), ("3", 1, None), ("3", 2, None)]
        self.store.import_rows([{**base, "event": event, "line": float(hour), "observed_at": f"2026-11-16T0{hour}:00:00Z",
                                 "analysis": json.dumps({"lean": lean}) if lean else None} for event, hour, lean in rows])
        self.assertEqual([(r["event"], r["line"]) for r in self.store.original_selections(2026)], [("1", 3), ("2", 2), ("3", 1)])

    def test_final_result_uses_saved_line_and_does_not_capture_postgame_quotes(self):
        self.observe()
        self.game.update(state="post", completed=True)
        self.game["total_quotes"][0]["line"] = 99.5
        self.row.update(homeScore=24, awayScore=20)
        result = self.observe("2026-11-17T05:00:00Z")
        self.assertEqual(result["latestLine"], 42.5)
        self.assertEqual(result["actualOutcome"], "Over")
        self.assertTrue(result["correct"])
        self.assertIsNone(result["analysis"])
        self.assertEqual(len(result["history"]), 1)

    def test_new_provider_is_not_reported_as_line_movement(self):
        self.observe()
        self.game["total_quotes"] = [{"line": 50.5, "book": "Book B", "book_id": "B"}]
        result = self.observe("2026-11-16T14:00:00Z")
        self.assertEqual(result["movement"], 0)
        self.assertEqual(result["firstObservedLine"], 50.5)
        self.assertEqual(result["originalLine"], 42.5)

    def test_new_model_reanalysis_retains_first_pick_and_history_survives_restart(self):
        self.observe()
        revised = copy.deepcopy(self.batch)
        revised["issued_at"] = "2026-11-16T13:30:00Z"
        revised["forecast"][0]["total_projection"]["total_samples"] = [30, 31, 32]
        self.store = LineTracker(self.store.path)
        result = self.observe("2026-11-16T14:00:00Z", [self.batch, revised])
        self.assertEqual(result["analysis"]["lean"], "Under")
        self.assertEqual(result["originalPick"]["lean"], "Over")
        self.assertEqual(result["forecastIssuedAt"], revised["issued_at"])

    def test_missing_and_invalid_quotes_do_not_become_zero_lines(self):
        self.game["total_quotes"] = [{"line": None, "book": "Book A", "book_id": "A"}, {"line": 42.25, "book": "Book A", "book_id": "A"}]
        result = self.observe()
        self.assertIsNone(result["latestLine"])
        self.assertIsNone(result["originalPick"])
        self.assertEqual(result["history"], [])

    def test_bootstrap_import_is_idempotent_and_retains_original_pick(self):
        first = self.observe()
        exported = self.store.export_rows()
        other = LineTracker(Path(self.temp.name) / "hosted.sqlite3")
        other.import_rows(exported)
        other.import_rows(exported)
        self.assertEqual(other.export_rows(), exported)
        self.store = other
        self.game["total_quotes"][0]["line"] = 45.5
        latest = self.observe("2026-11-16T14:00:00Z")
        self.assertEqual(latest["originalPick"], first["originalPick"])

    def test_live_score_and_push_stay_separate_from_decisive_results(self):
        self.game["total_quotes"][0]["line"] = 42
        self.observe()
        self.game.update(state="in", completed=False)
        self.row.update(homeScore=21, awayScore=21)
        live = self.observe("2026-11-17T02:00:00Z")
        self.assertIsNone(live["correct"])
        self.game.update(state="post", completed=True)
        final = self.observe("2026-11-17T05:00:00Z")
        self.assertEqual(final["actualOutcome"], "Push")
        self.assertIsNone(final["correct"])

    def test_spread_uses_home_sign_and_settles_at_original_line(self):
        _, spreads = scoreboard_quotes({"odds": [{"provider": {"id": "A", "name": "Book A"}, "spread": 3,
                                                   "pointSpread": {"home": {"close": {"line": "-3"}}}}]})
        self.game["spread_quotes"] = spreads
        self.batch["forecast"][0]["spread_projection"] = {"projected_home_margin": 5., "margin_samples": [4, 5, 6]}
        first = self.observe(market="marketSpread")
        self.assertEqual(first["originalPick"]["lean"], "Home")
        self.assertGreater(first["originalPick"]["push_probability"], 0)
        self.game["spread_quotes"][0]["line"] = "-6.5"
        moved = self.observe("2026-11-16T14:00:00Z", market="marketSpread")
        self.assertEqual(moved["analysis"]["lean"], "Away")
        self.assertEqual(moved["analysis"]["push_probability"], 0)
        self.assertEqual(moved["originalLine"], -3)
        self.assertEqual(moved["movement"], -3.5)
        other = LineTracker(Path(self.temp.name) / "spread-copy.db")
        other.import_rows(self.store.export_rows())
        self.store = other
        self.game.update(state="post", completed=True)
        self.row.update(homeScore=24, awayScore=21)
        final = self.observe("2026-11-17T05:00:00Z", market="marketSpread")
        self.assertEqual(final["actualOutcome"], "Push")
        self.assertIsNone(final["correct"])
        self.assertEqual(final["historyObservationCount"], 2)
        self.assertEqual(len(self.store.original_selections(2026)), 1)

    def test_spread_pick_em_and_late_forecast_do_not_create_retroactive_pick(self):
        self.game["spread_quotes"] = [{"line": "PK", "book": "Book A", "book_id": "A"}]
        self.batch["issued_at"] = "2026-11-16T13:30:00Z"
        self.batch["forecast"][0]["spread_projection"] = {"projected_home_margin": -3., "margin_samples": [-2, -3, -4]}
        first = self.observe(market="marketSpread")
        self.assertEqual(first["latestLine"], 0)
        self.assertIsNone(first["originalPick"])
        fresh = self.observe("2026-11-16T14:00:00Z", market="marketSpread")
        self.assertEqual(fresh["originalPick"]["lean"], "Away")
        self.assertEqual(fresh["originalIssuedAt"], "2026-11-16T14:00:00Z")
