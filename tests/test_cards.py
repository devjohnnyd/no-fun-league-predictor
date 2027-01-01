import base64
from datetime import datetime, timedelta, timezone
from functools import partial
import http.client
import json
from pathlib import Path
import tempfile
import threading
import types
import unittest
from http.server import ThreadingHTTPServer

from nfl_predictor.card_reader import SCHEMA, PROGRESSIVE_SCHEMA, ReadError, read_board, read_card, read_progressive, recognize
from nfl_predictor.card_desk import CardDesk
from nfl_predictor.card_server import CardHandler, Forecasts
from nfl_predictor.cards import CardError, break_even, centered, payout_return, score, suspect_rows, validate
from nfl_predictor.longshots import compare, odds_return, validate_offers
from nfl_predictor.progressive import needed_rate, score_progressive, validate_progressive

NOW = datetime(2027, 1, 1, 18, tzinfo=timezone.utc)
TEAMS = [("CLE", "IND"), ("SF", "PHI"), ("NE", "DEN"), ("TB", "LAR")]


def matchup(index, home, away, **changes):
    return {"eventId": str(index), "homeCode": home, "awayCode": away, "homeName": home, "awayName": away, "state": "pre",
            "kickoff": "2027-01-03T18:00Z", "forecastIssuedAt": "2027-01-01T12:00:00+00:00", "homeQb": f"{home} Starter", "awayQb": f"{away} Starter Sr.",
            "currentQbs": {"home": {"name": f"{home} Starter", "status": "No current designation reported"}, "away": {"name": f"{away} Starter"}},
            "spreadProjection": {"margin_samples": list(range(-20, 21))}, "totalProjection": {"total_samples": list(range(24, 65))},
            "marketSpread": {"latestLine": 0.}, "marketTotal": {"latestLine": 44.}, **changes}


def feed(**changes):
    return {"generatedAt": "2027-01-01T17:00:00+00:00", "period": {"season": 2026, "week": 17}, "seasonSchedule": {},
            "queries": {"matchups": {"rows": [matchup(i, h, a, **(changes if i == 0 else {})) for i, (h, a) in enumerate(TEAMS)]}}}


def spread(index, home_line, away_line):
    home, away = TEAMS[index]
    return {"kind": "spread", "home": home, "away": away, "sides": [{"number": 2 * index + 1, "side": home, "line": home_line}, {"number": 2 * index + 2, "side": away, "line": away_line}]}


def card(shift=7., payouts=((3, 6),), **changes):
    return {"name": "Test", "week": 17, "ties_lose": True, "payouts": [{"picks": p, "pays": r, "basis": "to"} for p, r in payouts],
            "rows": [spread(i, shift, shift) for i in range(4)], **changes}


def judged(value, **changes):
    data = feed(**changes)
    return score(validate(value, data), data, NOW)


class CardTests(unittest.TestCase):
    def test_to_one_returns_the_stake_and_for_one_does_not(self):
        self.assertEqual(payout_return({"pays": 19, "basis": "to"}), 20)
        self.assertEqual(payout_return({"pays": 19, "basis": "for"}), 19)
        self.assertAlmostEqual(break_even({"picks": 3, "pays": 7, "basis": "to"}), .5)

    def test_recommends_only_when_model_and_sportsbook_both_clear(self):
        good = judged(card())
        self.assertEqual(good["verdict"], "bet")
        self.assertEqual(len({s["event_id"] for s in good["best"]["sides"]}), 3)
        # The model still loves the home side, but the sportsbook has moved far the other way.
        data = feed()
        for game in data["queries"]["matchups"]["rows"]:
            game["spreadProjection"], game["marketSpread"] = {"margin_samples": list(range(0, 41))}, {"latestLine": 0.}
        value = card(shift=0., payouts=((3, 5),))
        result = score(validate(value, data), data, NOW)
        self.assertEqual(result["verdict"], "no_bet")
        self.assertGreater(result["sides"][0]["model"], .9)

    def test_no_payouts_gives_no_verdict(self):
        self.assertEqual(judged(card(payouts=()))["verdict"], "no_payouts")

    def test_over_unders_are_never_recommended(self):
        total = {"kind": "total", "home": "CLE", "away": "IND", "sides": [{"number": 90, "side": "Over", "line": 25}, {"number": 91, "side": "Under", "line": 63}]}
        result = judged(card(rows=[total], payouts=((1, 5),)))
        self.assertEqual(result["verdict"], "no_bet")
        self.assertTrue(all(not s["passes"] and "coin flip" in s["reason"] for s in result["sides"]))

    def test_started_stale_and_changed_games_are_not_estimated(self):
        cases = {"started": {"state": "in"}, "No saved": {"forecastIssuedAt": None}, "now starts": {"currentQbs": {"home": {"name": "New Man"}}},
                 "No sportsbook": {"marketSpread": None}}
        for text, change in cases.items():
            blocked = [s for s in judged(card(), **change)["sides"] if s["event_id"] == "0"]
            self.assertTrue(all(text in s["reason"] and s["model"] is None for s in blocked), text)
        late = feed()
        self.assertTrue(all("started" in s["reason"] for s in score(validate(card(), late), {**late, "generatedAt": "2027-01-03T18:00:00+00:00"}, NOW + timedelta(days=2))["sides"]))
        with self.assertRaisesRegex(CardError, "day old"):
            score(validate(card(), late), late, NOW + timedelta(days=2))

    def test_blank_lines_stay_unknown(self):
        result = judged(card(rows=[spread(0, None, 7.), *[spread(i, 7., 7.) for i in (1, 2, 3)]]))
        self.assertIsNone(next(s for s in result["sides"] if s["line"] is None)["model"])

    def test_validation_rejects_bad_cards(self):
        bad = [card(week=16), card(ties_lose=None), card(rows=[]), card(rows=[spread(0, 7.25, 7.)]), card(rows=[spread(0, 7., 7.)] * 2),
               card(rows=[{**spread(0, 7., 7.), "home": "KC"}]), card(payouts=((3, 6), (3, 9))), {**card(), "payouts": [{"picks": 3, "pays": 6, "basis": "x"}]}, None]
        for value in bad:
            with self.assertRaises(CardError):
                validate(value, feed())

    def test_home_team_comes_from_the_schedule(self):
        row = spread(0, 3., -3.)
        row["home"], row["away"] = row["away"], row["home"]
        self.assertEqual(validate(card(rows=[row]), feed())["rows"][0]["home"], "CLE")

    def test_flags_lines_that_break_the_card_pattern(self):
        rows = [spread(0, -8.5, -6.5), *[spread(i, -10.5, -3.5) for i in (1, 2, 3)]]
        self.assertEqual(suspect_rows({"rows": rows}), [0])
        self.assertEqual(suspect_rows({"rows": [spread(0, None, 1.), *rows[1:]]}), [])

    def test_sportsbook_line_recenters_the_model_spread(self):
        self.assertAlmostEqual(sum(centered([1, 2, 3], 10)) / 3, 10)


class LongShotTests(unittest.TestCase):
    def board(self, **changes):
        leg = {"text": "A TD", "player": "A", "stat": "touchdowns", "at_least": 1}
        return {"offers": [{"name": "Short", "odds": 300, "complete": True, "legs": [leg, leg]}, {"name": "Long", "odds": 1500, "complete": True, "legs": [leg, leg]},
                           {"name": "Cut off", "odds": 9000, "complete": False, "legs": [leg], **changes}]}

    def run_board(self, chance, game=("1", "1")):
        turns = iter([*game] * 5)
        estimator = types.SimpleNamespace(leg=lambda leg: {**leg, "chance": chance, "game": next(turns), "reason": ""})
        return compare(validate_offers(self.board()), feed(), estimator, now=NOW)

    def test_ranks_by_chance_for_the_payout_and_skips_hidden_parts(self):
        result = self.run_board(.3)
        self.assertEqual((result["best"], result["best_is_fair"]), ("Long", True))
        self.assertIsNone(result["offers"][-1]["value"])
        self.assertTrue(result["offers"][0]["linked"])
        self.assertFalse(self.run_board(.2)["best_is_fair"])

    def test_an_unknown_part_is_never_guessed(self):
        self.assertIsNone(self.run_board(None)["best"])

    def test_american_odds(self):
        self.assertEqual((odds_return(1600), odds_return(-200)), (17, 1.5))
        with self.assertRaises(CardError):
            validate_offers({"offers": [{"name": "x", "odds": 50, "complete": True, "legs": []}]})


def winners(**changes):
    rows = [{"kind": "winner", "home": h, "away": a, "sides": [{"number": 2 * i + 1, "side": a, "line": None}, {"number": 2 * i + 2, "side": h, "line": None}]}
            for i, (h, a) in enumerate(TEAMS)]
    total = {"kind": "total", "home": "CLE", "away": "IND", "sides": [{"number": 9, "side": "Over", "line": 44.5}, {"number": 10, "side": "Under", "line": 44.5}]}
    return {"name": "Progressive", "week": 17, "jackpot": 100, "stake": 5, "shared": None, "rows": [*rows, total], **changes}


class ProgressiveTests(unittest.TestCase):
    def judged(self, value=None, chances=((.8, .7), (.3, .6), (.8, .8), (.8, .8)), **first):
        data = feed(**first)
        for game, (book, model) in zip(data["queries"]["matchups"]["rows"], chances):
            game.update(marketHomeProbability=book, homeProbability=model)
        return score_progressive(validate_progressive(value or winners(), data), data, NOW)

    def test_marks_every_sportsbook_favorite_and_shows_disagreement(self):
        picks = self.judged()["picks"]
        self.assertEqual([p["numbers"] for p in picks], [[2], [3], [6], [8], [10]])
        self.assertEqual([p["disagrees"] for p in picks], [False, True, False, False, False])
        self.assertAlmostEqual(picks[1]["model"], .4)

    def test_over_unders_stay_coin_flips(self):
        moved = self.judged()["picks"][-1]
        self.assertEqual((moved["side"], moved["book"], moved["model"]), ("Under", .5, .5))
        even = self.judged(marketTotal={"latestLine": 44.5})["picks"][-1]
        self.assertEqual((even["side"], even["numbers"]), (None, [9, 10]))

    def test_compares_the_typical_pick_with_the_jackpot(self):
        value = winners(jackpot=40)
        self.assertAlmostEqual(needed_rate(value), 8 ** (-1 / 5))
        result = self.judged(value)
        self.assertEqual(result["verdict"], "book_only")
        self.assertLessEqual(needed_rate(value, result["split_ways"]), result["book"])
        self.assertGreater(needed_rate(value, result["split_ways"] + 1), result["book"])
        self.assertEqual(self.judged(winners(jackpot=1000))["verdict"], "both")
        small = self.judged(winners(jackpot=10))
        self.assertEqual((small["verdict"], small["split_ways"]), ("neither", 0))

    def test_one_unusable_game_blocks_the_whole_card(self):
        for change in ({"state": "in"}, {"forecastIssuedAt": None}, {"currentQbs": {"home": {"name": "New Man"}}}):
            result = self.judged(**change)
            self.assertEqual((result["verdict"], result["book"]), ("incomplete", None))
            self.assertEqual(result["picks"][0]["numbers"], [])
        self.assertEqual(self.judged(chances=((None, .7), (.3, .6), (.8, .8), (.8, .8)))["verdict"], "incomplete")
        with self.assertRaisesRegex(CardError, "day old"):
            data = feed()
            score_progressive(validate_progressive(winners(), data), data, NOW + timedelta(days=2))

    def test_validation_rejects_incomplete_cards(self):
        blank, uneven = winners(), winners()
        blank["rows"][0]["sides"][0]["number"] = None
        uneven["rows"][-1]["sides"][0]["line"] = 43.5
        for value in (blank, uneven, winners(jackpot=None), winners(stake=0), winners(jackpot=5), winners(week=16), winners(rows=[]), winners(rows=[None]),
                      winners(rows=None), winners(shared="yes"), winners(rows=[spread(0, 7., 7.)]), None):
            with self.assertRaises(CardError):
                validate_progressive(value, feed())


class FakeClient:
    def __init__(self, text, stop="end_turn"):
        self.message, self.sent = types.SimpleNamespace(stop_reason=stop, content=[types.SimpleNamespace(type="text", text=text)]), None
        self.beta = types.SimpleNamespace(messages=self)

    def stream(self, **request):
        self.sent = request
        return self

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False

    def get_final_message(self):
        return self.message


try:
    import anthropic  # noqa: F401
except ImportError:
    anthropic = None


@unittest.skipUnless(anthropic, "photo reading is an optional install")
class ReaderTests(unittest.TestCase):
    def test_sends_photos_and_schedule_and_returns_a_draft(self):
        client = FakeClient('{"rows": []}')
        self.assertEqual(read_card([("image/jpeg", "AAAA")], feed(), client), {"rows": []})
        content = client.sent["messages"][0]["content"]
        self.assertEqual(content[0]["source"]["data"], "AAAA")
        self.assertIn("IND (IND) at CLE (CLE)", content[1]["text"])
        self.assertEqual(client.sent["output_config"]["format"]["schema"], SCHEMA)

    def test_progressive_cards_use_their_own_form(self):
        client = FakeClient('{"jackpot": 5}')
        self.assertEqual(read_progressive([("image/jpeg", "AAAA")], feed(), client), {"jackpot": 5})
        self.assertEqual(client.sent["output_config"]["format"]["schema"], PROGRESSIVE_SCHEMA)

    def test_recognizes_the_card_and_refuses_ones_it_cannot_score(self):
        photo = [("image/jpeg", "AAAA")]
        answer = lambda kind: FakeClient(json.dumps({"kind": kind, "looks_like": "a college-only card."}))
        self.assertEqual(recognize(photo, answer("progressive")), "progressive")
        with self.assertRaisesRegex(ReadError, "looks like a college-only card. The checker can't"):
            recognize(photo, answer("other"))
        with self.assertRaisesRegex(ReadError, "one card at a time"):
            recognize(photo, answer("several"))

    def test_unfinished_or_broken_answers_are_errors(self):
        for client in (FakeClient("{}", "max_tokens"), FakeClient("{}", "refusal"), FakeClient("{", "end_turn")):
            with self.assertRaises(ReadError):
                read_board([("image/jpeg", "AAAA")], feed(), client)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        live = feed()
        live["generatedAt"] = datetime.now(timezone.utc).isoformat()
        for game in live["queries"]["matchups"]["rows"]:
            game["kickoff"] = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
            game["forecastIssuedAt"] = live["generatedAt"]
            game.update(homeProbability=.7, marketHomeProbability=.7)
        self.reads, self.kind = [], "card"
        Path(self.folder.name, "index.html").write_text("<html><head></head></html>")
        Path(self.folder.name, "sf.png").write_bytes(b"logo")
        self.asked = []
        source = types.SimpleNamespace(get=lambda: live, dashboard=lambda route, week=None: self.asked.append((route, week)) or b"{}")
        desk = CardDesk(source.get, self.folder.name, self.folder.name, reader=lambda images, data: self.reads.append(images) or card(),
                        progressive_reader=lambda images, data: winners(), recognizer=lambda images: self.kind)
        handler = partial(CardHandler, forecasts=source, desk=desk, web=self.folder.name, logos=self.folder.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.folder.cleanup()

    def post(self, path, body, **headers):
        link = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        link.request("POST", path, json.dumps(body), {"Content-Type": "application/json", **headers})
        response = link.getresponse()
        value = json.loads(response.read())
        link.close()
        return response.status, value

    def get(self, path, **headers):
        link = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        link.request("GET", path, headers=headers)
        response = link.getresponse()
        value = response.status, response.read(), response.getheader("Location")
        link.close()
        return value

    def test_dashboard_has_the_cards_tab_and_hosted_data(self):
        self.assertEqual(self.get("/?page=cards")[::2], (302, "/?page=cards&week=17&view=1&tab=dashboard"))
        self.assertNotIn("evil", self.get("/?page=evil")[2])
        self.assertEqual(self.get("/?week=17")[1], b"<html><head></head></html>")
        self.assertEqual(json.loads(self.get("/cards/api/status")[1]), {"enabled": True, "password": False, "cards": []})
        self.assertIn(b"Card checker", self.get("/cards/")[1])
        self.assertEqual(self.get("/live-week.json?week=16")[0], 200)
        self.assertEqual(self.get("/live-week.json?week=x/../y")[0], 200)
        self.assertEqual(self.asked, [("live-week.json", 16), ("live-week.json", None)])
        self.assertEqual(self.get("/team-logos/sf.png")[1], b"logo")
        for path in ("/team-logos/index.html", "/team-logos/../index.html", "/api/lock"):
            self.assertEqual(self.get(path)[0], 404)
        self.assertEqual(self.get("/?week=17", Host="evil.example")[0], 403)
        self.assertEqual(self.post("/api/refresh", {"week": 17})[0], 503)

    def test_a_saved_file_only_serves_its_own_week(self):
        path = Path(self.folder.name, "feed.json")
        path.write_text(json.dumps(feed()))
        saved = Forecasts(path)
        self.assertEqual(json.loads(saved.dashboard("live-week.json", 17))["period"]["week"], 17)
        for request in (("live-week.json", 16), ("performance.json", None)):
            with self.assertRaises(CardError):
                saved.dashboard(*request)

    def test_read_confirm_and_score(self):
        status, draft = self.post("/cards/api/read", {"images": [{"type": "image/jpeg", "data": base64.b64encode(b"x").decode()}]})
        self.assertEqual((status, draft["week"]), (200, 17))
        self.assertEqual(self.post("/cards/api/score", {"card": draft["card"]})[0], 422)
        self.assertFalse(list(Path(self.folder.name).rglob("*.json")))
        status, result = self.post("/cards/api/score", {"card": draft["card"], "confirmed": True})
        self.assertEqual((status, result["verdict"]), (200, "bet"))
        self.assertEqual(len(list(Path(self.folder.name, "scored").glob("*.json"))), 1)

    def test_progressive_read_confirm_and_score(self):
        photo = {"images": [{"type": "image/jpeg", "data": "eA=="}]}
        self.kind = "progressive"
        status, draft = self.post("/cards/api/read", photo)
        self.assertEqual((status, draft["progressive"]["jackpot"]), (200, 100))
        status, result = self.post("/cards/api/score", {"progressive": draft["progressive"], "confirmed": True})
        self.assertEqual((status, result["verdict"]), (200, "both"))
        self.assertEqual(self.post("/cards/api/read", {**photo, "kind": "other"})[0], 422)

    def test_other_sites_cannot_spend_money(self):
        photo = {"images": [{"type": "image/jpeg", "data": "eA=="}]}
        for headers in ({"Origin": "https://evil.example"}, {"Host": "evil.example"}, {"Content-Type": "text/plain"}):
            self.assertEqual(self.post("/cards/api/read", photo, **headers)[0], 403)
        self.assertEqual(self.reads, [])

    def test_rejects_bad_uploads_and_unknown_saved_cards(self):
        for body in ({"images": []}, {"images": [{"type": "image/gif", "data": "eA=="}]}, {"images": [{"type": "image/jpeg", "data": "?"}]}):
            self.assertEqual(self.post("/cards/api/read", body)[0], 422)
        self.assertEqual(self.post("/cards/api/open", {"name": "../secret.json"})[0], 422)


if __name__ == "__main__":
    unittest.main()
