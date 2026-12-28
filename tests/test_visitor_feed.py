import threading
import time
import unittest
from unittest.mock import patch

from nfl_predictor.server import WeekFeed


class VisitorFeedTests(unittest.TestCase):
    """Visitors get prompt answers; everything that records data still waits for fresh scores."""

    def setUp(self):
        self.feed = WeekFeed(2026, 19, {}, [], ttl=30)
        self.release, self.calls = threading.Event(), 0
        self.feed.cached, self.feed.updated = "earlier scores", time.monotonic() - 60

        def slow_get():
            self.calls += 1
            self.release.wait(5)
            self.feed.cached, self.feed.updated = "fresh scores", time.monotonic()
            return self.feed.cached
        self.get = patch.object(self.feed, "get", side_effect=slow_get)
        self.get.start()
        self.addCleanup(self.get.stop)
        self.addCleanup(self.release.set)

    def test_a_slow_update_shows_the_earlier_scores_and_runs_only_once(self):
        self.assertEqual([self.feed.get_soon(wait=.01), self.feed.get_soon(wait=.01)], ["earlier scores"] * 2)
        self.assertEqual(self.calls, 1)
        self.release.set()
        self.feed.updating.join(2)
        self.assertEqual(self.feed.cached, "fresh scores")

    def test_a_prompt_update_is_shown_straight_away(self):
        self.release.set()
        self.assertEqual(self.feed.get_soon(wait=2), "fresh scores")

    def test_first_loads_old_scores_and_finished_analysis_wait_for_fresh_data(self):
        self.release.set()
        for cached, updated in ((None, time.monotonic() - 60), ("earlier scores", time.monotonic() - 600), ("earlier scores", 0)):
            self.feed.cached, self.feed.updated, self.feed.updating = cached, updated, None
            self.assertEqual(self.feed.get_soon(wait=.01), "fresh scores")
            self.assertIsNone(self.feed.updating)

    def test_a_failed_update_keeps_the_earlier_scores(self):
        self.feed.get.side_effect = RuntimeError("Unavailable")
        with self.assertLogs("nfl_predictor.server", level="ERROR"):
            self.assertEqual(self.feed.get_soon(wait=2), "earlier scores")


if __name__ == "__main__":
    unittest.main()
