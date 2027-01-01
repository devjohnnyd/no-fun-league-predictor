"""Mark and judge a confirmed progressive card: pick every game on it, and a perfect card wins the pool.

The card is all or nothing, so its typical pick (the geometric mean) is compared with the rate the jackpot needs.
Chances are never multiplied into a chance of a perfect card.
"""
from datetime import datetime, timezone
import math

from .cards import CardError, MAX_FEED_AGE_HOURS, number, quarterback_notes, validate
from .freshness import timestamp

MAX_WAYS = 50


def validate_progressive(card, feed):
    """A clean copy matched to this week's games. Unlike other cards, every pick number and total line is needed."""
    if not isinstance(card, dict):
        raise CardError("The card is not readable")
    rows = card.get("rows")
    shared = card.get("shared")
    if shared is not None and not isinstance(shared, bool):
        raise CardError("Say whether winners split the jackpot, or leave it as not known")
    # The shared checks call a pick of a team a "spread"; a winner pick simply has no points.
    as_lines = [{**r, "kind": "spread" if r.get("kind") == "winner" else r.get("kind"),
                 "sides": [{**s, "line": None} if r.get("kind") == "winner" and isinstance(s, dict) else s for s in r.get("sides") or []]}
                if isinstance(r, dict) else r for r in rows] if isinstance(rows, list) else rows
    if isinstance(rows, list) and any(isinstance(r, dict) and r.get("kind") == "spread" for r in rows):
        raise CardError("This card has point spreads; read it as a printed card instead")
    clean = validate({"name": card.get("name") or "Progressive card", "week": card.get("week"), "ties_lose": True, "payouts": [], "rows": as_lines}, feed)
    for row in clean["rows"]:
        label = f"{row['away']} / {row['home']}"
        row["kind"] = "winner" if row["kind"] == "spread" else "total"
        if any(s["number"] is None for s in row["sides"]):
            raise CardError(f"{label}: enter both pick numbers")
        if row["kind"] == "total" and (None in (s["line"] for s in row["sides"]) or len({s["line"] for s in row["sides"]}) != 1):
            raise CardError(f"{label}: the over and under need the same line")
    jackpot, stake = number(card.get("jackpot"), "The jackpot", 1, 100_000_000), number(card.get("stake"), "The bet", 0.01, 100_000)
    if jackpot <= stake:
        raise CardError("The jackpot must be more than the bet")
    return {"name": clean["name"], "season": clean["season"], "week": clean["week"], "jackpot": jackpot, "stake": stake,
            "shared": shared, "rows": clean["rows"]}


def needed_rate(card, ways=1):
    return (card["jackpot"] / ways / card["stake"]) ** (-1 / len(card["rows"]))


def typical(chances):
    return math.exp(sum(map(math.log, chances)) / len(chances)) if chances and None not in chances and min(chances) > 0 else None


def score_progressive(card, feed, now=None):
    now = now or datetime.now(timezone.utc)
    if (now - timestamp(feed["generatedAt"])).total_seconds() > MAX_FEED_AGE_HOURS * 3600:
        raise CardError("The saved forecasts are more than a day old; refresh them first")
    games = {str(g["eventId"]): g for g in feed["queries"]["matchups"]["rows"]}
    picks = []
    for row in card["rows"]:
        game = games[row["event_id"]]
        kickoff, (changed, notes) = timestamp(game["kickoff"]), quarterback_notes(game)
        home, model = game.get("marketHomeProbability"), game.get("homeProbability")
        line = (game.get("marketTotal") or {}).get("latestLine")
        blocked = None
        if game["state"] != "pre" or now >= kickoff:
            blocked = "Game has started"
        elif row["kind"] == "winner":
            if model is None or not game.get("forecastIssuedAt") or timestamp(game["forecastIssuedAt"]) >= kickoff:
                blocked = "No saved pregame forecast"
            elif changed:
                blocked = "; ".join(changed) + ". Forecast is out of date"
            elif home is None:
                blocked = "No sportsbook price to compare"
        pick = {"kind": row["kind"], "event_id": row["event_id"], "game": f"{row['away']} at {row['home']}", "numbers": [], "side": None,
                "line": None, "book": None, "model": None, "disagrees": False, "notes": notes, "blocked": blocked}
        if blocked:
            pass
        elif row["kind"] == "winner":
            # The sportsbook favorite is marked; our model is the second opinion.
            side = row["home"] if home >= .5 else row["away"]
            book, ours = (home, model) if side == row["home"] else (1 - home, 1 - model)
            pick.update(side=side, book=book, model=ours, disagrees=ours < .5, numbers=[s["number"] for s in row["sides"] if s["side"] == side])
        else:
            # Over/unders count as coin flips however the line has moved, because ours have not beaten one.
            printed = row["sides"][0]["line"]
            side = None if line is None or line == printed else "Over" if line > printed else "Under"
            pick.update(side=side, line=printed, book=.5, model=.5, numbers=[s["number"] for s in row["sides"] if side in (None, s["side"])])
            if side:
                notes = pick["notes"] = [f"The line is now {line:g}"]
        picks.append(pick)
    needed = needed_rate(card)
    book, model = (None, None) if any(p["blocked"] for p in picks) else (typical([p[k] for p in picks]) for k in ("book", "model"))
    verdict = "incomplete" if book is None or model is None else \
        {(True, True): "both", (True, False): "book_only", (False, True): "model_only", (False, False): "neither"}[book >= needed, model >= needed]
    ways = 0
    if verdict in ("both", "book_only"):
        ways = max(n for n in range(1, MAX_WAYS + 1) if needed_rate(card, n) <= book)
    return {"name": card["name"], "week": card["week"], "verdict": verdict, "jackpot": card["jackpot"], "stake": card["stake"],
            "shared": card["shared"], "needed": needed, "book": book, "model": model, "split_ways": ways, "picks": picks,
            "forecast_as_of": feed["generatedAt"], "scored_at": now.isoformat(),
            "note": "Just for fun. One miss loses, so this card almost always loses. Favorites are popular, which makes a split pool more likely. "
                    "Over/unders are counted as coin flips, and ties are not allowed for."}
