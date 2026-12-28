import json
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from nfl_predictor.prop_model import STATS, UsageHistory, over_probability
from nfl_predictor.props import PropBook, PropService, american, box_value, choose, estimate, grade, implied, in_force, parse_quotes, person, reachable_incentives


def pick(player="A", kickoff="2026-12-28T18:00:00Z", **extra):
    return {"player": player, "pid": player, "espnId": "1", "team": "DET", "opponent": "NYG", "eventId": "9", "kickoff": kickoff, "stat": "receiving_yards",
            "side": "Over", "line": 50.5, "price": -150, "chance": .6, "chanceWithoutIncentive": .6, "implied": .58, "margin_removed": True, "reason": "", "incentives": [], **extra}


def market(name, outcomes, period="Game", status="O"):
    return {"description": name, "period": {"description": period}, "status": status,
            "outcomes": [{"description": d, "status": "O", "price": {"american": a, **({"handicap": h} if h else {})}} for d, a, h in outcomes]}


class QuoteTests(unittest.TestCase):
    def test_prices_and_margin(self):
        self.assertEqual(american("EVEN"), 100)
        self.assertAlmostEqual(implied(-200), 2 / 3)
        self.assertAlmostEqual(implied(150), .4)
        with self.assertRaises(ValueError):
            american("-50")

    def test_only_open_full_game_pairs_are_read(self):
        event = {"displayGroups": [{"markets": [
            market("Total Receptions - Amon-Ra St. Brown (DET)", [("Over", "-120", "6.5"), ("Under", "EVEN", "6.5")]),
            market("Total Receptions - Amon-Ra St. Brown (DET)", [("Over", "-120", "2.5"), ("Under", "-110", "2.5")], period="1st Quarter"),
            market("Total Rushing Yards - One Sided (DET)", [("Over", "-120", "40.5")]),
            market("Total Rushing Yards - Closed (DET)", [("Over", "-120", "40.5"), ("Under", "-110", "40.5")], status="S"),
            market("Anytime Touchdown Scorer", [("Amon-Ra St. Brown (DET)", "+110", None)])]}]}
        quotes = parse_quotes(event)
        self.assertEqual([(q["stat"], q["side"]) for q in quotes], [("receptions", "Over"), ("receptions", "Under"), ("touchdowns", "Yes")])
        self.assertAlmostEqual(quotes[0]["implied"] + quotes[1]["implied"], 1)
        self.assertFalse(quotes[2]["margin_removed"])

    def test_names_match_across_suffixes_and_accents(self):
        self.assertEqual(person("Kenneth Walker III"), person("Kenneth Walker"))
        self.assertEqual(person("Amon-Ra St. Brown"), person("AmonRa St Brown"))


class ChoiceTests(unittest.TestCase):
    def test_price_floor_one_pick_per_player_and_fewer_than_three(self):
        rows = [pick("A", price=-201, chanceWithoutIncentive=.9, implied=.8), pick("B", price=-200), pick("B", price=120, line=60.5, chanceWithoutIncentive=.5, implied=.45),
                pick("C", chanceWithoutIncentive=.9, implied=.5)]
        self.assertEqual([r["pid"] for r in choose(rows)], ["B"])

    def test_an_incentive_never_decides_the_list(self):
        rows = [pick("A", chance=.65, chanceWithoutIncentive=.55), pick("B", chance=.6), pick("C", chance=.6), pick("D", chance=.6)]
        self.assertNotIn("A", [r["pid"] for r in choose(rows)])

    def test_started_picks_are_never_replaced(self):
        early, late = pick("Early"), pick("Late", kickoff="2026-12-29T01:00:00Z")
        batches = [{"issuedAt": "2026-12-28T12:00:00Z", "picks": [early, late]},
                   {"issuedAt": "2026-12-28T20:00:00Z", "picks": [pick("New", kickoff="2026-12-29T01:00:00Z"), pick("Too late")]}]
        self.assertEqual([p["player"] for p in in_force(batches)], ["Early", "New"])


OTHER_TEAM = {"statistics": [{"name": "receiving", "keys": ["receptions", "receivingYards"], "athletes": [{"athlete": {"id": "2"}, "stats": ["1", "9"]}]}]}


class GradingTests(unittest.TestCase):
    def test_a_late_box_score_leaves_the_pick_pending(self):
        with tempfile.TemporaryDirectory() as folder:
            book = PropBook(Path(folder) / "props.sqlite3")
            book.save(2026, 16, {"issuedAt": "2026-12-28T12:00:00+00:00", "picks": [pick()]})
            for players in ([], [{"statistics": []}, {"statistics": []}], [OTHER_TEAM]):
                book.settle(2026, 16, [{"event_id": "9", "completed": True}], lambda url: json.dumps({"boxscore": {"players": players}}))
                self.assertEqual(book.view(2026, 16)["picks"][0]["result"], "Pending")

    def test_won_lost_push_and_no_action(self):
        self.assertEqual(grade(pick(), 51), "Won")
        self.assertEqual(grade(pick(side="Under"), 51), "Lost")
        self.assertEqual(grade(pick(line=51.), 51), "Push")
        self.assertEqual(grade(pick(stat="touchdowns", side="Yes", line=.5), 1), "Won")
        self.assertEqual(grade(pick(), None), "No action")

    def test_box_score_values(self):
        def table(name, keys, stats):
            return {"name": name, "keys": keys, "athletes": [{"athlete": {"id": "1"}, "stats": stats}]}
        summary = {"boxscore": {"players": [{"statistics": [
            table("passing", ["completions/passingAttempts", "passingYards", "passingTouchdowns"], ["20/35", "225", "2"]),
            table("rushing", ["rushingAttempts", "rushingYards", "rushingTouchdowns"], ["3", "-2", "1"])]}]}}
        self.assertEqual([box_value(summary, 1, s) for s in ("completions", "attempts", "passing_yards", "rushing_yards", "touchdowns", "receptions")], [20, 35, 225, -2, 1, 0])
        self.assertIsNone(box_value(summary, 2, "receptions"))

    def test_saved_before_kickoff_and_graded_once(self):
        with tempfile.TemporaryDirectory() as folder:
            book = PropBook(Path(folder) / "props.sqlite3")
            with self.assertRaisesRegex(ValueError, "before kickoff"):
                book.save(2026, 16, {"issuedAt": "2026-12-28T18:00:00+00:00", "picks": [pick()]})
            book.save(2026, 16, {"issuedAt": "2026-12-28T12:00:00+00:00", "picks": [pick()]})
            self.assertEqual(book.view(2026, 16)["picks"][0]["result"], "Pending")
            calls = []
            def get(url):
                calls.append(url)
                return json.dumps({"boxscore": {"players": [{"statistics": [{"name": "receiving", "keys": ["receptions", "receivingYards"], "athletes": [
                    {"athlete": {"id": "1"}, "stats": ["6", "88"]}]}]}, OTHER_TEAM]}})
            book.settle(2026, 16, [{"event_id": "9", "completed": False}], get)
            self.assertEqual(calls, [])
            for _ in range(2):
                book.settle(2026, 16, [{"event_id": "9", "completed": True}], get)
            self.assertEqual(len(calls), 1)
            view = book.view(2026, 16)
            self.assertEqual((view["picks"][0]["result"], view["picks"][0]["actual"], view["record"]["wins"]), ("Won", 88, 1))
            self.assertEqual(book.record(2026, (19, 22))["wins"], 0)


class ModelTests(unittest.TestCase):
    def setUp(self):
        rows = []
        for week in range(1, 11):
            for pid, team, opponent, position in (("wr", "DET", "NYG", "WR"), ("qb", "DET", "NYG", "QB")):
                row = {"player_id": pid, "player_display_name": pid, "position": position, "season": 2026, "week": week, "team": team, "opponent_team": opponent,
                       "receiving_tds": 0, "rushing_tds": 0, **{stat: 0. for stat in STATS}}
                row.update({"receiving_yards": 60. if week < 10 else 500., "receptions": 5.} if pid == "wr" else {"attempts": 30., "passing_yards": 250.})
                rows.append(row)
        self.frame = pd.DataFrame(rows)
        self.history = UsageHistory(self.frame)

    def test_usage_ignores_the_target_week(self):
        self.assertAlmostEqual(self.history.baseline("wr", 2026, 10)["receiving_yards"], 60)
        self.assertIsNone(self.history.baseline("wr", 2026, 4))

    def test_probabilities_are_complete(self):
        model = {"receptions": {"beta": [1.] + [0.] * 6, "edges": [1, 2, 3], "ratios": [[.5, 1., 1., 1.5]] * 4}}
        over, push = over_probability(model, "receptions", 4., 4.)
        self.assertGreater(push, 0)
        self.assertLess(over + push, 1)

    def test_incentives_need_a_reachable_regular_season_target(self):
        rows = self.frame[self.frame.player_id.eq("wr") & self.frame.week.lt(10)]
        base = self.history.baseline("wr", 2026, 10)
        entry = {"stat": "rec_yards", "target": 600, "status": "confirmed", "url": "https://example.com", "scope": "regular season"}
        self.assertEqual(reachable_incentives([entry], rows, base, 10)[0]["needed"], 60)
        self.assertEqual(reachable_incentives([{**entry, "target": 900}], rows, base, 10), [])
        self.assertEqual(reachable_incentives([{**entry, "scope": "regular season + playoff berth (NOT yet clinched)"}], rows, base, 10), [])
        self.assertEqual(reachable_incentives([entry], rows, base, 19), [])

    def test_injured_players_and_unprojected_quarterbacks_are_left_out(self):
        stats = {stat: {"beta": [1.] + [0.] * 6, "edges": [1, 2, 3], "ratios": [[.5, 1., 1., 1.5]] * 4} for stat in STATS}
        directory = {("wr", "DET"): {"pid": "wr", "position": "WR", "espn_id": "1"}, ("qb", "DET"): {"pid": "qb", "position": "QB", "espn_id": "2"}}
        quotes = [{"player": p, "team": "DET", "stat": s, "side": "Over", "line": l, "price": -110, "implied": .5, "margin_removed": True}
                  for p, s, l in (("wr", "receiving_yards", 55.5), ("qb", "passing_yards", 240.5), ("nobody", "receptions", 3.5))]
        game = {"home": "DET", "away": "NYG", "event_id": "9", "kickoff": "2026-12-28T18:00:00Z"}
        forecast = {"spread_projection": {"projected_home_margin": 3.}, "total_projection": {"projected_total": 45.}, "home_qb": {"id": "other"}, "away_qb": {"id": "x"}}
        rows, skipped = estimate(stats, self.history, directory, quotes, game, forecast, {"1": "Questionable"}, {}, 2026, 10)
        self.assertEqual(rows, [])
        self.assertEqual(skipped, {"injury designation": 1, "not the projected quarterback": 1, "player not matched": 1})
        rows, _ = estimate(stats, self.history, directory, quotes[:1], game, forecast, {}, {}, 2026, 10)
        self.assertEqual(rows[0]["chance"], rows[0]["chanceWithoutIncentive"])


class RefreshTests(unittest.TestCase):
    """The service against fake downloads; week 2 is being priced and week 1 is complete."""
    COLUMNS = "player_id,player_display_name,position,season,week,season_type,game_id,team,opponent_team,passing_yards,attempts,completions,passing_tds,rushing_yards,carries,receiving_yards,receptions,targets,rushing_tds,receiving_tds"

    def service(self, folder, downloads):
        def lines(*teams):
            return "\n".join([self.COLUMNS, *(f"p{t},Player {t},WR,2026,1,REG,g,{t},XXX,0,0,0,0,0,0,50,5,7,0,0" for t in teams)]).encode()
        files = [lines(*teams) for teams in downloads]
        self.calls = []
        def get(url):
            self.calls.append(url)
            if "stats_player" in url:
                return files.pop(0) if "2026" in url else (self.COLUMNS + "\npOLD,Old,WR,2025,1,REG,g,DET,XXX,0,0,0,0,0,0,50,5,7,0,0").encode()
            return b"[]"
        model = Path(folder) / "model.json"
        model.write_text('{"model": {}}')
        return PropService(Path(folder), model, Path(folder), get)

    def refresh(self, service):
        dataset = {"players": [], "schedule": [{"season": 2026, "week": 1, "home_team": "DET", "away_team": "NYG", "home_score": 20}]}
        batches = [{"season": 2026, "week": 2, "issued_at": "2026-09-15T00:00:00+00:00", "forecast": [{"espn_id": "9", "spread_projection": {}, "total_projection": {}}]}]
        batches[0]["forecast"][0].update(spread_projection={"x": 1}, total_projection={"x": 1})
        games = [{"event_id": "9", "state": "pre", "kickoff": "2099-09-20T17:00:00Z", "home_name": "Lions", "away_name": "Giants"}]
        return service.refresh(2026, 2, dataset, batches, games)

    def test_an_incomplete_player_file_is_downloaded_again(self):
        with tempfile.TemporaryDirectory() as folder:
            self.refresh(self.service(folder, [("DET",), ("DET", "NYG")]))
            self.assertEqual(sum("2026" in url for url in self.calls if "stats_player" in url), 2)
        with tempfile.TemporaryDirectory() as folder, self.assertRaisesRegex(ValueError, "lack 1 completed"):
            self.refresh(self.service(folder, [("DET",), ("DET",)]))

    def test_no_prices_keeps_the_saved_list(self):
        with tempfile.TemporaryDirectory() as folder:
            service = self.service(folder, [("DET", "NYG")])
            service.book.save(2026, 2, {"issuedAt": "2026-09-15T12:00:00+00:00", "picks": [pick(kickoff="2099-09-20T17:00:00Z")]})
            self.assertIsNone(self.refresh(service))
            self.assertEqual(len(service.book.view(2026, 2)["picks"]), 1)


if __name__ == "__main__":
    unittest.main()
