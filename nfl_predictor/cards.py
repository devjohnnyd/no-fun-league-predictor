"""Compare a confirmed parlay card's lines and payouts with the saved forecasts and the sportsbook line.

Every pick on these cards must win, so a ticket of N picks paying R in total needs each pick to hit R ** (-1 / N) of
the time. Picks are judged one at a time against that rate; their chances are never multiplied into a ticket chance.
"""
from collections import Counter
from datetime import datetime, timezone
import math
import re

import numpy as np

from .features import normalize_team
from .freshness import timestamp
from .totals import line_analysis, spread_analysis

# 272 past errors put roughly three points of noise on each chance, so a bare pass is not enough.
CUSHION = 0.02
MAX_FEED_AGE_HOURS = 24
TOTALS_REASON = "Over/unders have not beaten a coin flip in testing"


class CardError(ValueError):
    """A problem the person confirming the card can fix; the message is shown to them."""


def number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise CardError(f"{label} must be a number from {low} to {high}")
    return float(value)


def payout_return(payout):
    """Total returned per $1 staked. "19 to 1" returns the stake as well; "19 for 1" does not."""
    return payout["pays"] + (1 if payout["basis"] == "to" else 0)


def break_even(payout):
    return payout_return(payout) ** (-1 / payout["picks"])


def validate(card, feed):
    """A clean copy of the card matched to this week's games. Lines left blank stay unknown and are never guessed."""
    if not isinstance(card, dict):
        raise CardError("The card is not readable")
    period = feed["period"]
    if card.get("week") != period["week"]:
        raise CardError(f"This card is for week {card.get('week')}, but the forecasts are for week {period['week']}")
    if not isinstance(card.get("ties_lose"), bool):
        raise CardError("Say whether a tie loses on this card")
    games = {frozenset((normalize_team(g["homeCode"]), normalize_team(g["awayCode"]))): g for g in feed["queries"]["matchups"]["rows"]}
    rows, numbers, seen = [], set(), set()
    if not isinstance(card.get("rows"), list) or not 0 < len(card["rows"]) <= 64:
        raise CardError("The card needs between 1 and 64 rows")
    for row in card["rows"]:
        if not isinstance(row, dict) or not isinstance(row.get("sides"), list) or len(row["sides"]) != 2 or not all(isinstance(s, dict) for s in row["sides"]):
            raise CardError("Every row needs two sides")
        teams = [normalize_team(str(row.get(key) or "").strip().upper()) for key in ("away", "home")]
        game, label = games.get(frozenset(teams)), " / ".join(teams)
        if game is None:
            raise CardError(f"{label} is not on this week's schedule")
        kind, sides = row.get("kind"), []
        if kind not in ("spread", "total"):
            raise CardError(f"{label}: unknown kind of bet")
        if (game["eventId"], kind) in seen:
            raise CardError(f"{label} has two {kind} rows")
        seen.add((game["eventId"], kind))
        for side in row["sides"]:
            name, printed, line = str(side.get("side") or "").strip(), side.get("number"), side.get("line")
            name = normalize_team(name.upper()) if kind == "spread" else name.title()
            if line is not None:
                line = number(line, f"{label} line", *((-60, 60) if kind == "spread" else (1, 149)))
                if not (line * 2).is_integer():
                    raise CardError(f"{label}: lines are whole or half points")
            if printed is not None:
                printed = int(number(printed, f"{label} pick number", 1, 999))
                if printed in numbers:
                    raise CardError(f"Pick number {printed} appears twice")
                numbers.add(printed)
            sides.append({"number": printed, "side": name, "line": line})
        if {s["side"] for s in sides} != (set(teams) if kind == "spread" else {"Over", "Under"}):
            raise CardError(f"{label}: the two sides do not match the game")
        rows.append({"kind": kind, "away": normalize_team(game["awayCode"]), "home": normalize_team(game["homeCode"]),
                     "event_id": str(game["eventId"]), "sides": sides})
    payouts = []
    for payout in card.get("payouts") or []:
        if not isinstance(payout, dict) or payout.get("basis") not in ("to", "for"):
            raise CardError('Each payout is either "to 1" or "for 1"')
        clean = {"picks": int(number(payout.get("picks"), "Picks in a payout", 1, 32)),
                 "pays": number(payout.get("pays"), "A payout", 0.01, 10_000_000), "basis": payout["basis"]}
        if payout_return(clean) <= 1:
            raise CardError("A winning payout must return more than the stake")
        payouts.append(clean)
    if len({p["picks"] for p in payouts}) != len(payouts):
        raise CardError("Two payouts are listed for the same number of picks")
    return {"name": str(card.get("name") or "Parlay card")[:80], "season": period["season"], "week": period["week"],
            "ties_lose": card["ties_lose"], "payouts": sorted(payouts, key=lambda p: p["picks"]), "rows": rows}


def suspect_rows(card):
    """Rows whose two lines break the card's own pattern. Each card shifts every game by the same amount."""
    gaps = {}
    for index, row in enumerate(card.get("rows") or []):
        lines = [s.get("line") for s in row.get("sides") or []]
        if len(lines) != 2 or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in lines):
            continue
        if row["kind"] == "total":
            by_side = {str(s.get("side")).title(): s["line"] for s in row["sides"]}
            if set(by_side) != {"Over", "Under"}:
                continue
            gap = by_side["Under"] - by_side["Over"]
        else:
            gap = sum(lines)
        gaps.setdefault(row["kind"], {})[index] = gap
    suspects = []
    for found in gaps.values():
        usual, count = Counter(found.values()).most_common(1)[0]
        if count >= 3:
            suspects += [index for index, gap in found.items() if gap != usual]
    return sorted(suspects)


def centered(samples, target):
    """The model's spread of results moved so its average sits on the sportsbook line."""
    samples = np.asarray(samples, dtype=float)
    return np.rint(samples - samples.mean() + target).tolist()


def side_chance(row, side, margin, total, ties_lose):
    if row["kind"] == "total":
        result = line_analysis({"total_samples": total}, side["line"])
        win = result["over_probability" if side["side"] == "Over" else "under_probability"]
    else:
        home = side["side"] == row["home"]
        result = spread_analysis({"margin_samples": margin}, side["line"] if home else -side["line"])
        win = result["home_cover_probability" if home else "away_cover_probability"]
    return win if ties_lose else win / (1 - result["push_probability"])


def person(name):
    return re.sub(r"\s+(jr|sr|ii|iii|iv)\.?$", "", str(name).strip().lower())


def quarterback_notes(game):
    """(changed, questionable) starters since the saved forecast."""
    changed, notes = [], []
    for key in ("away", "home"):
        before, now = game.get(key + "Qb"), (game.get("currentQbs") or {}).get(key) or {}
        if before and now.get("name") and person(before) != person(now["name"]):
            changed.append(f"{now['name']} now starts for {game[key + 'Code']}")
        status = str(now.get("status") or game.get(key + "QbStatus") or "")
        if status and not status.lower().startswith("no current"):
            notes.append(f"{now.get('name') or before}: {status}")
    return changed, notes


def score(card, feed, now=None):
    """Judge every side of a validated card, then the best ticket of each size the card pays."""
    now = now or datetime.now(timezone.utc)
    if (now - timestamp(feed["generatedAt"])).total_seconds() > MAX_FEED_AGE_HOURS * 3600:
        raise CardError("The saved forecasts are more than a day old; refresh them first")
    games = {str(g["eventId"]): g for g in feed["queries"]["matchups"]["rows"]}
    sides = []
    for row in card["rows"]:
        game = games[row["event_id"]]
        spread, total = game.get("spreadProjection") or {}, game.get("totalProjection") or {}
        quote = (game.get("marketSpread" if row["kind"] == "spread" else "marketTotal") or {}).get("latestLine")
        changed, notes = quarterback_notes(game)
        kickoff = timestamp(game["kickoff"])
        blocked = None
        if game["state"] != "pre" or now >= kickoff:
            blocked = "Game has started"
        elif not game.get("forecastIssuedAt") or timestamp(game["forecastIssuedAt"]) >= kickoff or \
                not (spread.get("margin_samples") if row["kind"] == "spread" else total.get("total_samples")):
            blocked = "No saved pregame forecast"
        elif changed:
            blocked = "; ".join(changed) + ". Forecast is out of date"
        elif quote is None:
            blocked = "No sportsbook line to compare"
        for side in row["sides"]:
            entry = {**side, "kind": row["kind"], "event_id": row["event_id"], "game": f"{row['away']} at {row['home']}",
                     "notes": notes, "blocked": blocked or ("Line not entered" if side["line"] is None else None),
                     "model": None, "market": None, "market_line": quote}
            if not entry["blocked"]:
                if row["kind"] == "spread":
                    margins, totals = (spread["margin_samples"], centered(spread["margin_samples"], -quote)), (None, None)
                else:
                    margins, totals = (None, None), (total["total_samples"], centered(total["total_samples"], quote))
                entry["model"], entry["market"] = (side_chance(row, side, m, t, card["ties_lose"]) for m, t in zip(margins, totals))
            sides.append(entry)
    usable = [s for s in sides if not s["blocked"] and s["kind"] == "spread"]
    usable.sort(key=lambda s: -min(s["model"], s["market"]))
    ranked, used = [], set()
    for side in usable:
        if side["event_id"] not in used:
            used.add(side["event_id"])
            ranked.append(side)
    tickets = []
    for payout in card["payouts"]:
        needed, picks = break_even(payout), ranked[:payout["picks"]]
        enough = len(picks) == payout["picks"]
        cushion = min(min(s["model"], s["market"]) for s in picks) - needed if enough else None
        tickets.append({**payout, "break_even": needed, "picks_found": [s["number"] for s in picks], "cushion": cushion,
                        "sides": picks if enough else [], "good": enough and cushion >= CUSHION})
    good = [t for t in tickets if t["good"]]
    best = max(good, key=lambda t: t["cushion"]) if good else None
    easiest = min((t["break_even"] for t in tickets), default=None)
    for side in sides:
        reasons = [side["blocked"]] if side["blocked"] else []
        if not reasons and side["kind"] == "total":
            reasons = [TOTALS_REASON]
        elif not reasons and easiest is not None:
            reasons = [f"{name} chance is too low" for name, key in (("Model", "model"), ("Sportsbook", "market")) if side[key] < easiest + CUSHION]
        side["passes"], side["reason"] = not reasons and easiest is not None, "; ".join(reasons)
    sides.sort(key=lambda s: -(min(s["model"], s["market"]) if s["model"] is not None else -1))
    verdict = "no_payouts" if not tickets else "bet" if best else "no_bet"
    return {"name": card["name"], "week": card["week"], "verdict": verdict, "best": best, "tickets": tickets, "sides": sides,
            "cushion": CUSHION, "forecast_as_of": feed["generatedAt"], "scored_at": now.isoformat(),
            "note": "Experimental. Spread picks are unproven, over/unders are never recommended, and a good price can still lose."}
