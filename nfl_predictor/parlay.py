"""Printed parlay cards: fixed spreads and totals where every pick must win and ties can lose.

Card files describe someone's own ticket, so they live under the ignored `work/` directory, never in Git or a feed.
"""
from .features import normalize_team
from .freshness import timestamp
from .totals import line_analysis, spread_analysis


def valid_line(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 150 or not float(value * 2).is_integer():
        raise ValueError("Printed line must be a whole or half point")
    return float(value)


def propositions(card):
    """Each printed row as two numbered sides. A spread row is laid by the favorite and given to the underdog."""
    seen, rows = set(), []
    for row in card["rows"]:
        line = valid_line(row["line"])
        if row["kind"] == "spread":
            favorite, underdog = normalize_team(row["favorite"]), normalize_team(row["underdog"])
            home, away = normalize_team(row["home"]), None
            if home not in (favorite, underdog) or favorite == underdog:
                raise ValueError("Printed home team must be one side of the spread")
            away = underdog if home == favorite else favorite
            sides = [(row["numbers"][0], favorite, -line), (row["numbers"][1], underdog, line)]
        elif row["kind"] == "total":
            home, away = normalize_team(row["home"]), normalize_team(row["away"])
            sides = [(row["numbers"][0], "Over", line), (row["numbers"][1], "Under", line)]
        else:
            raise ValueError("Unknown printed proposition")
        for number, side, side_line in sides:
            if number in seen:
                raise ValueError(f"Printed number {number} appears twice")
            seen.add(number)
            rows.append({"number": number, "kind": row["kind"], "home": home, "away": away, "side": side, "line": side_line})
    return rows


def settle(prop, game, ties_lose):
    """Won, Lost, Push or Pending for one side at its printed line."""
    if not game.get("completed"):
        return "Pending"
    if prop["kind"] == "total":
        margin = game["home_score"] + game["away_score"] - prop["line"]
        margin = margin if prop["side"] == "Over" else -margin
    else:
        margin = game["home_score"] - game["away_score"]
        margin = (margin if prop["side"] == prop["home"] else -margin) + prop["line"]
    return "Won" if margin > 0 else "Lost" if margin < 0 or ties_lose else "Push"


def chance(prop, forecast, ties_lose):
    """The saved pregame distribution read at the printed line. A tie counts against the pick when ties lose."""
    if prop["kind"] == "total":
        if not forecast.get("total_projection"):
            return None
        result = line_analysis(forecast["total_projection"], prop["line"])
        win = result["over_probability" if prop["side"] == "Over" else "under_probability"]
    else:
        if not forecast.get("spread_projection"):
            return None
        home_line = prop["line"] if prop["side"] == prop["home"] else -prop["line"]
        result = spread_analysis(forecast["spread_projection"], home_line)
        win = result["home_cover_probability" if prop["side"] == prop["home"] else "away_cover_probability"]
    push = result["push_probability"]
    return win if ties_lose else win / (1 - push)


def review(card, games, forecasts):
    """Grade the card's marked picks and rank the model's best side of every printed row."""
    ties_lose = card.get("ties_lose", True)
    by_teams = {(normalize_team(g["home"]), normalize_team(g["away"])): g for g in games}
    rows = []
    for prop in propositions(card):
        game = by_teams.get((prop["home"], prop["away"]))
        if not game:
            raise ValueError(f"{prop['away']} at {prop['home']} is not on this week's schedule")
        forecast = forecasts.get(str(game["event_id"]))
        if forecast and timestamp(forecast["issued_at"]) >= timestamp(game["kickoff"]):
            raise ValueError("Forecast was issued after kickoff")
        rows.append({**prop, "event_id": str(game["event_id"]), "kickoff": game["kickoff"],
                     "chance": chance(prop, forecast, ties_lose) if forecast else None, "result": settle(prop, game, ties_lose)})
    marked = set(card.get("picks", []))
    if marked - {row["number"] for row in rows}:
        raise ValueError("A marked pick is not a printed number")
    groups = {}
    for row in rows:
        groups.setdefault((row["event_id"], row["kind"]), []).append(row)
    model = [max(pair, key=lambda r: r["chance"]) for pair in groups.values() if all(r["chance"] is not None for r in pair)]
    model.sort(key=lambda r: -r["chance"])
    needed = card.get("minimum_picks", 15)
    mine = [row for row in rows if row["number"] in marked]
    results = [row["result"] for row in mine]
    status = "No picks recorded" if not mine else "Void" if len(mine) < needed else "Lost" if "Lost" in results else \
        "Pending" if "Pending" in results else "Won"
    return {"picks": mine, "status": status, "ties_lose": ties_lose, "minimum_picks": needed, "model": model,
            "model_record": {name.lower(): sum(r["result"] == name for r in model) for name in ("Won", "Lost", "Push", "Pending")},
            "note": "Experimental probabilities. Games are not independent, so they must not be multiplied into a chance of a perfect card."}


def review_feed(card, feed):
    """Review against a saved week feed, reading each game's saved projection."""
    if (card["season"], card["week"]) != (feed["period"]["season"], feed["period"]["week"]):
        raise ValueError("Parlay card is for a different season or week")
    games, forecasts = [], {}
    for row in feed["queries"]["matchups"]["rows"]:
        games.append({"event_id": row["eventId"], "home": row["homeCode"], "away": row["awayCode"], "kickoff": row["kickoff"],
                      "completed": row["state"] == "post", "home_score": row["homeScore"], "away_score": row["awayScore"]})
        if row.get("spreadProjection") and row.get("totalProjection"):
            forecasts[row["eventId"]] = {"issued_at": row["forecastIssuedAt"], "spread_projection": row["spreadProjection"], "total_projection": row["totalProjection"]}
    return review(card, games, forecasts)
