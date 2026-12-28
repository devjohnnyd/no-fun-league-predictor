import json
import random
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from nfl_predictor.automation import planned_jobs
from nfl_predictor.bracket import Matchups, Season, agrees, official_standings, play_out, simulate
from nfl_predictor.dataset import replace_season
from nfl_predictor.live import coverage
from nfl_predictor.server import WeekFeed, current_week, playoff_record
from nfl_predictor.sources import fetch_scoreboard
from nfl_predictor.standings import DIVISION
from nfl_predictor.totals import spread_projection
from nfl_predictor.weeks import POSTSEASON_TABLES, dataset_for, load_scoreboard, scoreboard_scopes, split_postseason, valid_week, week_label


def event(name, headline):
    return {"id": name, "competitions": [{"notes": [{"headline": headline}]}]}


def scheduled(week, home="BUF", away="KC", day="2027-01-16", **extra):
    return {"game_id": f"2026_{week}_{away}_{home}", "season": 2026, "week": week, "home_team": home, "away_team": away, "espn": f"{week}{home}",
            "gameday": day, "gametime": "16:30", "home_score": None, "away_score": None, **extra}


def empty(**tables):
    return {**{table: [] for table in POSTSEASON_TABLES}, "players": [], **tables}


class WeekTests(unittest.TestCase):
    def test_labels_scopes_and_limits(self):
        self.assertEqual([week_label(w) for w in (18, 19, 20, 21, 22)], ["Week 18", "Wild Card", "Divisional", "Conference Championships", "Super Bowl"])
        self.assertEqual((scoreboard_scopes(18), scoreboard_scopes(19), scoreboard_scopes(21)), ([(2, 18)], [(3, 1)], [(3, 3)]))
        self.assertFalse(valid_week(0) or valid_week(23) or valid_week(True))

    def test_super_bowl_is_found_by_name_and_never_the_pro_bowl(self):
        def load(url):
            number = int(url.split("week=")[1].split("&")[0])
            events = [event("pro", "Pro Bowl"), event("sb", "Super Bowl LXI")] if number == 4 else []
            return {"season": {"year": 2026, "type": 3}, "week": {"number": number}, "events": events}, url
        payload, url = load_scoreboard(2026, 22, load)
        self.assertEqual([e["id"] for e in payload["events"]], ["sb"])
        self.assertIn("week=4", url)

    def test_wrong_season_type_or_short_round_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "different season"):
            load_scoreboard(2026, 19, lambda url: ({"season": {"year": 2026, "type": 2}, "week": {"number": 1}, "events": [{}] * 6}, url))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            load_scoreboard(2026, 19, lambda url: ({"season": {"year": 2026, "type": 3}, "week": {"number": 1}, "events": [{}] * 5}, url))

    def test_playoff_rows_stay_out_of_regular_weeks(self):
        dataset = split_postseason(empty(schedule=[scheduled(18), scheduled(19)], snaps=[["2026_18_KC_BUF", "BUF"], ["2026_19_KC_BUF", "BUF"]]))
        self.assertIs(dataset_for(dataset, 2026, 18), dataset)
        self.assertEqual([g["week"] for g in dataset["schedule"]], [18])
        merged = dataset_for(dataset, 2026, 20)
        self.assertEqual(([g["week"] for g in merged["schedule"]], len(merged["snaps"])), ([18, 19], 2))
        self.assertEqual(len(dataset_for(dataset, 2027, 20)["schedule"]), 1)

    def test_replacing_a_season_replaces_its_playoffs(self):
        old = {**split_postseason(empty(schedule=[scheduled(19), {**scheduled(19), "season": 2025, "game_id": "2025_19_KC_BUF"}])), "created_at": "a", "sources": [], "quality": {}}
        new = {**split_postseason(empty(schedule=[scheduled(20)])), "created_at": "b", "sources": [], "quality": {}}
        self.assertEqual([(g["season"], g["week"]) for g in replace_season(old, new, 2026)["postseason"]["schedule"]], [(2025, 19), (2026, 20)])

    def test_rounds_follow_week_18_before_matchups_are_known(self):
        dataset = split_postseason(empty(schedule=[scheduled(18, day="2027-01-10")]))
        at = lambda text: datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
        self.assertEqual(current_week(dataset, 2026, at("2027-01-11T12:00")), 18)
        self.assertEqual(current_week(dataset, 2026, at("2027-01-13T12:00")), 19)
        jobs = planned_jobs(dataset, 2026, at("2027-01-13T12:00"))
        self.assertEqual([(j["week"], j["mode"]) for j in jobs], [(19, "full")])

    def test_missing_playoff_games_block_the_next_round(self):
        class Engine:
            schedule = {f"g{i}": {**scheduled(19), "game_id": f"g{i}", "home_score": 20, "away_score": 10} for i in range(5)}
            team_by_game = {(f"g{i}", team): {} for i in range(5) for team in ("BUF", "KC")}
        self.assertEqual(len(coverage(Engine, 2026, 20)["missing_games"]), 1)
        self.assertTrue(coverage(Engine, 2026, 19)["missing_games"] == [])

    def test_playoff_margins_cannot_be_a_tie(self):
        with patch("nfl_predictor.totals.predict_total", return_value=[1.]):
            model = {"model": None, "residuals": [-1, 0, 2]}
            self.assertEqual(spread_projection(model, {})["margin_samples"], [0, 1, 3])
            self.assertEqual(spread_projection(model, {}, ties=False)["margin_samples"], [1, 3])


class PlayoffFeedTests(unittest.TestCase):
    metadata = {"teams": {"BUF": {"name": "Buffalo Bills", "logo_file": "buf.png"}}}

    def manifest(self, home):
        game = {"event_id": "1", "kickoff": "2027-01-16T05:00Z", "home": home, "away": "TBD", "state": "pre", "completed": False, "time_tbd": True}
        return {"season": 2026, "week": 19, "retrieved_at": "2026-12-28T20:00:00+00:00", "games": [game]}

    def test_undecided_games_show_and_fill_in(self):
        feed = WeekFeed(2026, 19, self.metadata, [], split_postseason(empty()), ttl=0)
        with patch("nfl_predictor.server.fetch_week", side_effect=[self.manifest("TBD"), self.manifest("BUF")]):
            row = feed.get()["queries"]["matchups"]["rows"][0]
            self.assertEqual((row["homeName"], row["homeLogo"], row["timeTbd"], row["pick"]), ("TBD", None, True, None))
            self.assertEqual(feed.get()["queries"]["matchups"]["rows"][0]["homeName"], "Buffalo Bills")

    def test_record_counts_first_picks_only(self):
        rows = [{"originalCorrect": True, "marketSpread": {"correct": False, "originalPick": {}}, "marketTotal": {"correct": None, "originalPick": {"lean": "Over"}, "actualOutcome": "Push"}},
                {"originalCorrect": None}]
        self.assertEqual([(r["wins"], r["losses"], r["pushes"]) for r in playoff_record(rows)], [(1, 0, 0), (0, 1, 0), (0, 0, 1)])


class Chances:
    def __init__(self, value=.5):
        self.value, self.asked = value, []

    def home_chance(self, week, home, away, bye=False):
        self.asked.append((week, home, away, bye))
        return self.value


def official():
    teams = {"AFC": [], "NFC": []}
    for team, division in DIVISION.items():
        teams[division[:3]].append(team)
    return {team: {"seed": place, "clinched": "e" if place > 7 else "x"} for league in teams.values() for place, team in enumerate(league, 1)}


class SavedScoreboardTests(unittest.TestCase):
    def test_second_super_bowl_lookup_saves_only_the_answer_used(self):
        def answer(request, timeout):
            week = 5 if "week=5" in request.full_url else 4
            found = {} if week == 5 else {"season": {"year": 2026, "type": 3}, "week": {"number": 4}, "events": [event("sb", "Super Bowl LXI")]}
            return Reply(json.dumps(found).encode())
        with tempfile.TemporaryDirectory() as folder, patch("nfl_predictor.sources.urlopen", answer):
            path = Path(folder) / "scoreboard.json"
            payload, receipt = fetch_scoreboard(2026, 22, path)
            self.assertEqual([e["id"] for e in payload["events"]], ["sb"])
            self.assertIn("week=4", receipt["url"])
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["scoreboard.json"])
            with self.assertRaises(FileExistsError):
                fetch_scoreboard(2026, 22, path)


class Reply:
    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.content


class BracketTests(unittest.TestCase):
    def test_reseeding_byes_and_neutral_final(self):
        seeds = {"AFC": [f"A{i}" for i in range(1, 8)], "NFC": [f"N{i}" for i in range(1, 8)]}
        games = []
        def upsets(week, home, away, bye):
            games.append((week, home, away, bye))
            return away if week == 19 else home
        reached = play_out(seeds, upsets)
        self.assertEqual(games[:3], [(19, "A2", "A7", False), (19, "A3", "A6", False), (19, "A4", "A5", False)])
        self.assertEqual(games[3:6], [(20, "A1", "A7", True), (20, "A5", "A6", False), (21, "A1", "A5", False)])
        self.assertEqual([len(reached[s]) for s in ("playoffs", "divisional", "conference", "superBowl", "champion")], [14, 8, 4, 2, 1])

    def test_finished_games_are_fixed_and_shares_add_up(self):
        seeds = official()
        afc = sorted((t for t in seeds if DIVISION[t].startswith("AFC")), key=lambda t: seeds[t]["seed"])
        games = [{**scheduled(18), "home_score": 20, "away_score": 10}, {**scheduled(19, home=afc[1], away=afc[6]), "home_score": 10, "away_score": 20}]
        result = simulate(2026, {"schedule": games}, Chances(), seeds, runs=300)
        teams = {t["team"]: t for t in result["teams"]}
        self.assertTrue(result["seedsFinal"])
        self.assertEqual([sum(t["league"] == league for t in result["teams"]) for league in ("AFC", "NFC")], [7, 7])
        self.assertEqual((teams[afc[1]]["divisional"], teams[afc[6]]["divisional"], teams[afc[0]]["divisional"]), (0, 1, 1))
        for stage, size in (("playoffs", 14), ("divisional", 8), ("conference", 4), ("superBowl", 2), ("champion", 1)):
            self.assertAlmostEqual(sum(t[stage] for t in result["teams"]), size)

    def test_projected_fields_respect_official_clinches(self):
        table = Season([])
        seeds = table.seeds(random.Random(1))
        self.assertEqual([len({DIVISION[t] for t in league[:4]}) for league in seeds.values()], [4, 4])
        clinched = {team: {"seed": 1, "clinched": None} for team in DIVISION}
        self.assertTrue(agrees(seeds, clinched))
        clinched[seeds["AFC"][0]]["clinched"] = "e"
        self.assertFalse(agrees(seeds, clinched))

    def test_clinch_letters_match_espn(self):
        seeds = Season([]).seeds(random.Random(1))
        for letter, allowed in (("x", range(1, 8)), ("y", range(5, 8)), ("z", range(1, 5)), ("*", [1])):
            for place, team in enumerate(seeds["NFC"], 1):
                table = {t: {"seed": 1, "clinched": letter if t == team else None} for t in DIVISION}
                self.assertEqual(agrees(seeds, table), place in allowed, (letter, place))

    def test_super_bowl_home_label_gives_no_edge(self):
        matchups = Matchups.__new__(Matchups)
        matchups.cache, matchups.released = {}, {}
        matchups.estimate = lambda week, home, away, bye: .6
        self.assertAlmostEqual(matchups.home_chance(22, "BUF", "SF"), .5)
        self.assertEqual(matchups.home_chance(21, "BUF", "KC"), .6)
        matchups.cache, matchups.released = {}, {(22, "SF", "BUF"): .7}
        self.assertAlmostEqual(matchups.home_chance(22, "BUF", "SF"), .3)

    def test_head_to_head_breaks_a_tie(self):
        table = Season([("BUF", "MIA", 1.), ("NE", "BUF", 1.), ("MIA", "NYJ", 1.)])
        self.assertEqual(table.order(["NYJ", "MIA"], random.Random(1), True)[0], "MIA")

    def test_partial_standings_are_an_error(self):
        with self.assertRaisesRegex(ValueError, "32 teams"):
            official_standings({"children": []}, 2026)


if __name__ == "__main__":
    unittest.main()
