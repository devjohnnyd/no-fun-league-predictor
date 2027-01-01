"""Compare ready-made long-shot prop bets from a photographed board. These are fun bets, never recommendations.

Legs are compared one at a time with the rate the odds require, odds_return ** (-1 / legs). Legs in the same game move
together, so the legs are never multiplied into a chance that the whole bet wins.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import logging
import math

from .cards import MAX_FEED_AGE_HOURS, CardError, number, quarterback_notes
from .features import normalize_team
from .freshness import timestamp
from .prop_model import STATS, UsageHistory, load_players
from .props import BOOK, MAX_DISAGREEMENT, ODDS, UNSAFE, PropService, estimate, parse_quotes, person, player_directory
from .storage import read_json

log = logging.getLogger(__name__)
MAX_OFFERS, MAX_LEGS = 20, 12


def odds_return(odds):
    """Total returned per $1 staked at American odds."""
    return 1 + (odds / 100 if odds > 0 else 100 / -odds)


def validate_offers(board):
    offers = board.get("offers") if isinstance(board, dict) else None
    if not isinstance(offers, list) or not 0 < len(offers) <= MAX_OFFERS:
        raise CardError(f"The board needs between 1 and {MAX_OFFERS} bets")
    result = []
    for offer in offers:
        if not isinstance(offer, dict):
            raise CardError("A bet on the board is not readable")
        name = str(offer.get("name") or "Unnamed bet")[:80]
        odds = int(number(offer.get("odds"), f"{name} odds", -100_000, 1_000_000))
        if abs(odds) < 100:
            raise CardError(f"{name}: American odds are at least +100 or -100")
        if not isinstance(offer.get("complete"), bool):
            raise CardError(f"{name}: say whether every part of the bet is listed")
        legs = []
        if not isinstance(offer.get("legs"), list) or not 0 < len(offer["legs"]) <= MAX_LEGS:
            raise CardError(f"{name} needs between 1 and {MAX_LEGS} parts")
        for leg in offer["legs"]:
            if not isinstance(leg, dict) or leg.get("stat") not in {*STATS, "other"}:
                raise CardError(f"{name} has an unreadable part")
            clean = {"text": str(leg.get("text") or "")[:120], "player": str(leg.get("player") or "").strip()[:60], "stat": leg["stat"], "at_least": None}
            if leg["stat"] != "other":
                if not clean["player"]:
                    raise CardError(f"{name}: a player is missing")
                clean["at_least"] = int(number(leg.get("at_least"), f"{name}: {clean['player']}", 1, 600))
            legs.append(clean)
        result.append({"name": name, "odds": odds, "complete": offer["complete"], "legs": legs})
    return {"offers": result}


class LegEstimator:
    """Chances for single legs from the saved prop model and current public prices, using only pregame information."""
    def __init__(self, feed, state_dir, now=None, service=None):
        self.now, self.service = now or datetime.now(timezone.utc), service or PropService(state_dir)
        self.season, self.week = feed["period"]["season"], feed["period"]["week"]
        self.games = feed["queries"]["matchups"]["rows"]
        frame = load_players([self.service.player_file(year, self.now) for year in (self.season - 1, self.season)])
        published = set(frame.loc[frame.season.eq(self.season), ["week", "team"]].itertuples(index=False, name=None))
        missing = [1 for week, games in feed["seasonSchedule"].items() if int(week) < self.week for g in games for side in ("homeCode", "awayCode")
                   if (int(week), normalize_team(g[side])) not in published]
        if missing:
            raise CardError(f"Player statistics still lack {len(missing)} completed team games; try again later")
        self.history, self.directory = UsageHistory(frame), player_directory([], frame, self.season)
        self.model, self.quotes = read_json(self.service.model_path)["model"], {}

    def find(self, name):
        """The one current player with this name whose team plays this week; an ambiguous name stays unknown."""
        playing = {normalize_team(g[side]): g for g in self.games for side in ("homeCode", "awayCode")}
        found = [(team, playing[team]) for who, team in self.directory if who == person(name) and team in playing]
        return found[0] if len(found) == 1 else (None, None)

    def load_prices(self, games):
        """Prices for the games involved. Without them a leg falls back to the model alone, and says so."""
        try:
            links = {}
            for group in json.loads(self.service.get(f"{ODDS}/football/nfl?marketFilterId=def&preMatchOnly=true&lang=en")):
                for event in group.get("events", []):
                    names = {c["home"]: c["name"] for c in event.get("competitors", [])}
                    links[(names.get(True), names.get(False))] = event["link"]

            def load(game):
                link = links.get((game["homeName"], game["awayName"]))
                groups = json.loads(self.service.get(f"{ODDS}{link}?lang=en")) if link else []
                return game["eventId"], [q for group in groups for e in group.get("events", []) if not e.get("live") for q in parse_quotes(e)]
            with ThreadPoolExecutor(max_workers=3) as pool:
                self.quotes.update(pool.map(load, games))
        except Exception:
            log.exception("Prop prices unavailable")

    def leg(self, leg):
        unknown = {**leg, "chance": None, "model": None, "price": None, "game": None}
        if leg["stat"] == "other":
            return {**unknown, "reason": "Our model does not cover this kind of bet"}
        team, game = self.find(leg["player"])
        if game is None:
            return {**unknown, "reason": "Player not matched to one of this week's teams"}
        unknown["game"] = str(game["eventId"])
        if game["state"] != "pre" or self.now >= timestamp(game["kickoff"]):
            return {**unknown, "reason": "Game has started"}
        if not game.get("forecastIssuedAt") or timestamp(game["forecastIssuedAt"]) >= timestamp(game["kickoff"]) or \
                not game.get("spreadProjection") or not game.get("totalProjection"):
            return {**unknown, "reason": "No saved pregame forecast"}
        changed, _ = quarterback_notes(game)
        if changed:
            return {**unknown, "reason": "; ".join(changed) + ". Forecast is out of date"}
        injuries = {person(i["name"]): i.get("status") for side in ("home", "away") for i in game.get(side + "Injuries") or []}
        for side in ("home", "away"):
            current = (game.get("currentQbs") or {}).get(side) or {}
            if current.get("name") and current.get("status") in UNSAFE:
                injuries[person(current["name"])] = current["status"]
        status = injuries.get(person(leg["player"]))
        if status in UNSAFE:
            return {**unknown, "reason": f"Listed as {status}"}
        line, home = leg["at_least"] - .5, normalize_team(game["homeCode"])
        touchdown = leg["stat"] == "touchdowns"
        if touchdown and leg["at_least"] != 1:
            return {**unknown, "reason": "Only one or more touchdowns can be estimated"}
        quote = next((q for q in self.quotes.get(game["eventId"], []) if person(q["player"]) == person(leg["player"]) and q["team"] == team
                      and q["stat"] == leg["stat"] and q["line"] == line and q["side"] in {"Over", "Yes"}), None)
        price = quote["implied"] if quote else None

        def quarterback(side):
            return {"id": self.directory.get((person(game.get(side + "Qb") or ""), normalize_team(game[side + "Code"])), {}).get("pid")}
        rows, skipped = estimate(
            self.model, self.history, self.directory,
            [{"player": leg["player"], "team": team, "stat": leg["stat"], "side": "Yes" if touchdown else "Over", "line": line, "price": 0, "implied": price}],
            {"home": home, "away": normalize_team(game["awayCode"]), "event_id": game["eventId"], "kickoff": game["kickoff"], "neutral": game.get("neutral")},
            {"detail": {"weather": game.get("weather") or {}}, "spread_projection": game["spreadProjection"], "total_projection": game["totalProjection"],
             "home_qb": quarterback("home"), "away_qb": quarterback("away")}, injuries, {}, self.season, self.week)
        model = rows[0]["chanceWithoutIncentive"] if rows else None
        known = {**unknown, "model": model, "price": price}
        if model is None and price is None:
            return {**known, "reason": "Not enough to go on: " + (next(iter(skipped), "no estimate") or "no estimate")}
        if model is not None and price is not None:
            if abs(model - price) > MAX_DISAGREEMENT:
                return {**known, "chance": min(model, price), "reason": "Model and sportsbook price disagree, so the lower one is used"}
            return {**known, "chance": (model + price) / 2, "reason": f"Average of our model and {BOOK}'s price"}
        return {**known, "chance": model if model is not None else price, "reason": "Our model only" if price is None else f"{BOOK}'s price only, which runs high"}


def compare(board, feed, estimator=None, state_dir="work/tracker", now=None):
    """Rank fully readable bets by how their typical leg compares with what the odds need."""
    now = now or datetime.now(timezone.utc)
    if (now - timestamp(feed["generatedAt"])).total_seconds() > MAX_FEED_AGE_HOURS * 3600:
        raise CardError("The saved forecasts are more than a day old; refresh them first")
    if estimator is None:
        estimator = LegEstimator(feed, state_dir, now)
        games = {g["eventId"]: g for offer in board["offers"] for leg in offer["legs"] for g in [estimator.find(leg["player"])[1]] if g and g["state"] == "pre"}
        estimator.load_prices(list(games.values()))
    offers = []
    for offer in board["offers"]:
        legs = [estimator.leg(leg) for leg in offer["legs"]]
        games = [leg["game"] for leg in legs if leg["game"]]
        problem = "Some parts of this bet are not visible" if not offer["complete"] else \
            "We can't estimate every part" if any(leg["chance"] is None for leg in legs) else None
        needed = odds_return(offer["odds"]) ** (-1 / len(legs)) if offer["complete"] else None
        typical = None if problem else math.exp(sum(math.log(leg["chance"]) for leg in legs) / len(legs))
        offers.append({**offer, "legs": legs, "needed": needed, "typical": typical, "value": typical / needed if typical else None,
                       "problem": problem, "linked": len(set(games)) < len(games), "wins_per_20": round(20 * (odds_return(offer["odds"]) - 1), 2)})
    ranked = sorted((o for o in offers if o["value"]), key=lambda o: -o["value"])
    best = ranked[0]["name"] if ranked else None
    return {"week": feed["period"]["week"], "best": best, "best_is_fair": bool(ranked) and ranked[0]["value"] >= 1,
            "offers": ranked + [o for o in offers if not o["value"]], "forecast_as_of": feed["generatedAt"], "scored_at": now.isoformat(),
            "note": "Just for fun. Long shots usually lose, and these estimates are experimental. Stake only what you are happy to lose."}
