"""Weekly top props: public prices, experimental estimates, an append-only record and box-score grading."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading
import unicodedata
from urllib.request import Request, urlopen

from .features import normalize_team
from .freshness import timestamp
from .prop_model import MIN_GAMES, OPPORTUNITY, STATS, UsageHistory, factors, load_players, over_probability, project
from .sources import ESPN
from .storage import read_json, sha256
from .weeks import all_games

log = logging.getLogger(__name__)
BOOK = "Bovada"
ODDS = "https://www.bovada.lv/services/sports/event/coupon/events/A/description"
PLAYER_FILES = "https://github.com/nflverse/nflverse-data/releases/download/stats_player/stats_player_week_{}.csv"
MARKETS = {"Total Passing Yards": "passing_yards", "Total Passing Attempts": "attempts", "Total Completions": "completions",
           "Total Passing Touchdowns": "passing_tds", "Total Rushing Yards": "rushing_yards", "Total Rush Attempts": "carries",
           "Total Receiving Yards": "receiving_yards", "Total Receptions": "receptions"}
SHORTEST_PRICE = -200
MAX_DISAGREEMENT = .15
PICKS = 3
# Late-season games 2023-2025 showed no extra usage for players close to a round-number milestone, so this
# stays small, is shown beside the plain estimate, and never decides which props are listed.
INCENTIVE_BUMP = .03
ROOT = Path(__file__).resolve().parents[1]
INCENTIVE_STATS = {"receptions": ("receptions",), "rec_yards": ("receiving_yards",), "rush_yards": ("rushing_yards",), "pass_yards": ("passing_yards",),
                   "scrimmage_yards": ("rushing_yards", "receiving_yards"), "touchdowns": ("touchdowns",), "rec_touchdowns": ("touchdowns",), "rush_touchdowns": ("touchdowns",)}
UNSAFE = {"Out", "Doubtful", "Questionable", "Injured Reserve", "IR", "Suspension", "Inactive", "Physically Unable to Perform"}


def fetch(url):
    with urlopen(Request(url, headers={"User-Agent": "NoFunLeaguePredictor/4.0"}), timeout=30) as response:
        return response.read()


def person(name):
    text = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c)).casefold()
    return re.sub(r"[^a-z]", "", re.sub(r"\b(jr|sr|ii|iii|iv|v)\b\.?", "", text))


def american(value):
    if str(value).upper() == "EVEN":
        return 100
    price = int(str(value).replace("+", ""))
    if abs(price) < 100:
        raise ValueError("Invalid American price")
    return price


def implied(price):
    return -price / (100 - price) if price < 0 else 100 / (100 + price)


def parse_quotes(event):
    """Full-game player prices. Paired over/under prices have the book's margin removed; one-sided ones cannot."""
    quotes = []
    for group in event.get("displayGroups", []):
        for market in group.get("markets", []):
            if market.get("status") != "O" or market.get("period", {}).get("description") != "Game":
                continue
            outcomes = [o for o in market.get("outcomes", []) if o.get("status") == "O" and o.get("price", {}).get("american")]
            if market["description"] == "Anytime Touchdown Scorer":
                for outcome in outcomes:
                    who = re.fullmatch(r"(.+?) \((\w+)\)", outcome["description"].strip())
                    if who:
                        price = american(outcome["price"]["american"])
                        quotes.append({"player": who[1], "team": normalize_team(who[2]), "stat": "touchdowns", "side": "Yes", "line": .5,
                                       "price": price, "implied": implied(price), "margin_removed": False})
                continue
            match = re.fullmatch(r"(.+?) - (.+?) \((\w+)\)", market["description"].strip())
            if not match or match[1] not in MARKETS:
                continue
            lines = {}
            for outcome in outcomes:
                if outcome["description"] in {"Over", "Under"} and outcome["price"].get("handicap"):
                    lines.setdefault(float(outcome["price"]["handicap"]), {})[outcome["description"]] = american(outcome["price"]["american"])
            for line, pair in lines.items():
                if len(pair) == 2:
                    total = sum(implied(p) for p in pair.values())
                    quotes += [{"player": match[2], "team": normalize_team(match[3]), "stat": MARKETS[match[1]], "side": side, "line": line, "price": price,
                                "implied": implied(price) / total, "margin_removed": True} for side, price in pair.items()]
    unique = {(q["player"], q["team"], q["stat"], q["side"], q["line"]): q for q in quotes}
    return list(unique.values())


def reachable_incentives(entries, season_rows, base, week):
    """Regular-season targets this player could realistically hit this week, from totals recomputed here."""
    if week > 18:
        return []
    found = []
    for entry in entries:
        stats = INCENTIVE_STATS.get(entry["stat"])
        if not stats or not entry.get("target") or "NOT yet clinched" in (entry.get("scope") or "") or "not reported" in (entry.get("scope") or ""):
            continue
        column = {"rec_touchdowns": "receiving_tds", "rush_touchdowns": "rushing_tds"}.get(entry["stat"])
        current = float(season_rows[column].sum()) if column else float(sum(season_rows[stat].sum() for stat in stats))
        needed = entry["target"] - current
        usual = sum(base[stat] for stat in stats)
        if 0 < needed <= (1 if stats == ("touchdowns",) else 1.25 * usual):
            found.append({"stat": entry["stat"], "target": entry["target"], "current": current, "needed": needed, "bonus": entry.get("bonus_usd"),
                          "status": entry["status"], "url": entry["url"], "published": entry.get("published"),
                          "families": sorted({OPPORTUNITY[stat] for stat in stats})})
    return found


def estimate(model, history, directory, quotes, game, forecast, injuries, incentives, season, week):
    """Every priced prop we can evaluate honestly. Unknown players, injuries or quarterbacks are left out, not assumed healthy."""
    rows, skipped = [], {}
    weather = forecast.get("detail", {}).get("weather", {})
    margin, total = forecast["spread_projection"]["projected_home_margin"], forecast["total_projection"]["projected_total"]
    for quote in quotes:
        home = quote["team"] == game["home"]
        if quote["team"] not in (game["home"], game["away"]):
            continue
        player = directory.get((person(quote["player"]), quote["team"]))
        reason = None
        if not player:
            reason = "player not matched"
        elif injuries.get(player["espn_id"] or "") in UNSAFE or injuries.get(person(quote["player"])) in UNSAFE:
            reason = "injury designation"
        base = None if reason else history.baseline(player["pid"], season, week)
        if not reason and (not base or player["position"] not in STATS[quote["stat"]][1] or base[quote["stat"]] < STATS[quote["stat"]][2]):
            reason = "too little recent usage"
        if not reason and player["position"] == "QB" and forecast["home_qb" if home else "away_qb"].get("id") != player["pid"]:
            reason = "not the projected quarterback"
        if reason:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        context = {"margin": margin if home else -margin, "total": total, "wind": weather.get("wind_mph") if weather.get("outdoor") else 0.,
                   "qb_id": forecast["home_qb" if home else "away_qb"].get("id")}
        opponent = game["away"] if home else game["home"]
        values = factors(history, quote["stat"], player["pid"], player["position"], season, week, quote["team"], opponent, home and not game.get("neutral"), context)
        projected = project(model, quote["stat"], base[quote["stat"]], values)
        season_rows = history.players[player["pid"]]
        season_rows = season_rows[season_rows.season.eq(season) & season_rows.week.lt(week)]
        targets = [t for t in reachable_incentives(incentives.get((person(quote["player"]), quote["team"]), []), season_rows, base, week)
                   if OPPORTUNITY[quote["stat"]] in t["families"]]
        boosted = projected * (1 + INCENTIVE_BUMP) if targets else projected
        def side_chance(value):
            over, push = over_probability(model, quote["stat"], value, quote["line"])
            return over if quote["side"] in {"Over", "Yes"} else 1 - over - push
        rows.append({**quote, "pid": player["pid"], "espnId": player["espn_id"], "position": player["position"], "opponent": opponent,
                     "eventId": str(game["event_id"]), "kickoff": game["kickoff"], "usual": base[quote["stat"]], "projected": boosted,
                     "chance": side_chance(boosted), "chanceWithoutIncentive": side_chance(projected), "incentives": targets,
                     "reason": reason_text(quote, base, boosted, values, season_rows, opponent)})
    return rows, skipped


def reason_text(quote, base, projected, values, season_rows, opponent):
    """One line of plain evidence behind the estimate."""
    stat, name = quote["stat"], STATS[quote["stat"]][0]
    games = len(season_rows)
    if stat == "touchdowns":
        text = f"Scored in {int(season_rows.touchdowns.gt(0).sum())} of {games} games"
    else:
        hits = int((season_rows[stat] > quote["line"]).sum() if quote["side"] == "Over" else (season_rows[stat] < quote["line"]).sum())
        text = f"Projected {projected:.0f} {name}; went {quote['side'].lower()} {quote['line']:g} in {hits} of {games} games" if projected >= 10 else \
            f"Projected {projected:.1f} {name}; went {quote['side'].lower()} {quote['line']:g} in {hits} of {games} games"
    if abs(values["opponent"]) >= .08:
        text += f"; {opponent} allows {abs(values['opponent']) * 100:.0f}% {'more' if values['opponent'] > 0 else 'less'} than average"
    if values["wind"] > .3:
        text += "; windy forecast"
    if values["new_qb"]:
        text += "; new quarterback"
    return text


def choose(rows, count=PICKS, exclude=()):
    """Most likely to hit, averaging our plain estimate with the price. Large disagreements usually mean we are missing news."""
    eligible = [r for r in rows if r["price"] >= SHORTEST_PRICE]
    eligible = [r for r in eligible if abs(r["chanceWithoutIncentive"] - r["implied"]) <= MAX_DISAGREEMENT and r["pid"] not in exclude]
    chosen, used = [], set()
    for row in sorted(eligible, key=lambda r: (-(r["chanceWithoutIncentive"] + r["implied"]), r["pid"], r["stat"], r["line"])):
        if row["pid"] not in used:
            used.add(row["pid"])
            chosen.append(row)
        if len(chosen) == count:
            break
    return chosen


def in_force(batches):
    """The list as it stood at each kickoff: a started pick is never replaced, an unstarted one may be."""
    current = []
    for batch in batches:
        issued = timestamp(batch["issuedAt"])
        kept = [p for p in current if timestamp(p["kickoff"]) <= issued]
        fresh = [p for p in batch["picks"] if timestamp(p["kickoff"]) > issued and p["pid"] not in {k["pid"] for k in kept}]
        current = kept + [{**p, "issuedAt": batch["issuedAt"]} for p in fresh[:PICKS - len(kept)]]
    return sorted(current, key=lambda p: (p["kickoff"], p["player"]))


def box_value(summary, espn_id, stat):
    """The player's official total, zero if he played without recording one, or None if he did not appear."""
    keys = {"passing_yards": ("passing", "passingYards"), "attempts": ("passing", "completions/passingAttempts"), "completions": ("passing", "completions/passingAttempts"),
            "passing_tds": ("passing", "passingTouchdowns"), "rushing_yards": ("rushing", "rushingYards"), "carries": ("rushing", "rushingAttempts"),
            "receiving_yards": ("receiving", "receivingYards"), "receptions": ("receiving", "receptions")}
    wanted = [("rushing", "rushingTouchdowns"), ("receiving", "receivingTouchdowns")] if stat == "touchdowns" else [keys[stat]]
    appeared, total = False, 0.
    for team in summary.get("boxscore", {}).get("players", []):
        for table in team.get("statistics", []):
            for athlete in table.get("athletes", []):
                if str(athlete["athlete"]["id"]) != str(espn_id) or not athlete.get("stats"):
                    continue
                appeared = True
                for category, key in wanted:
                    if table["name"] == category:
                        value = athlete["stats"][table["keys"].index(key)]
                        if "/" in value:
                            value = value.split("/")[0 if stat == "completions" else 1]
                        total += float(value)
    return total if appeared else None


def box_score_ready(summary):
    """A game can be final before its player tables are published; an empty table is not a player who sat out."""
    teams = summary.get("boxscore", {}).get("players", [])
    return len(teams) == 2 and all(any(a.get("stats") for table in team.get("statistics", []) for a in table.get("athletes", [])) for team in teams)


def grade(pick, value):
    if value is None:
        return "No action"
    if value == pick["line"]:
        return "Push"
    return "Won" if (value > pick["line"]) == (pick["side"] in {"Over", "Yes"}) else "Lost"


class PropBook:
    """Append-only weekly prop lists and their results."""
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS batches (season INTEGER, week INTEGER, issued_at TEXT, payload TEXT, sha256 TEXT, PRIMARY KEY(season, week, issued_at))")
            db.execute("CREATE TABLE IF NOT EXISTS results (season INTEGER, week INTEGER, pick TEXT, result TEXT, actual REAL, graded_at TEXT, PRIMARY KEY(season, week, pick))")

    @staticmethod
    def key(pick):
        return ":".join(str(pick[k]) for k in ("eventId", "pid", "stat", "side", "line"))

    def save(self, season, week, batch):
        issued = timestamp(batch["issuedAt"])
        if any(timestamp(p["kickoff"]) <= issued for p in batch["picks"]):
            raise ValueError("A prop pick must be saved before kickoff")
        text = json.dumps(batch, sort_keys=True, allow_nan=False)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO batches VALUES (?, ?, ?, ?, ?)", (season, week, batch["issuedAt"], text, hashlib.sha256(text.encode()).hexdigest()))

    def batches(self, season, week):
        with closing(sqlite3.connect(self.path)) as db:
            return [json.loads(row[0]) for row in db.execute("SELECT payload FROM batches WHERE season=? AND week=? ORDER BY issued_at", (season, week))]

    def results(self, season, week):
        with closing(sqlite3.connect(self.path)) as db:
            return {row[0]: {"result": row[1], "actual": row[2]} for row in db.execute("SELECT pick, result, actual FROM results WHERE season=? AND week=?", (season, week))}

    def settle(self, season, week, games, get=fetch):
        """Grade finished games once, from the box score."""
        done, finished = self.results(season, week), {str(g["event_id"]) for g in games if g.get("completed")}
        for pick in in_force(self.batches(season, week)):
            if self.key(pick) in done or pick["eventId"] not in finished:
                continue
            summary = json.loads(get(f"{ESPN}/summary?event={pick['eventId']}"))
            if not box_score_ready(summary):
                continue
            value = box_value(summary, pick["espnId"], pick["stat"])
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("INSERT OR IGNORE INTO results VALUES (?, ?, ?, ?, ?, ?)",
                           (season, week, self.key(pick), grade(pick, value), value, datetime.now(timezone.utc).isoformat()))

    def record(self, season, weeks):
        """Wins and losses among picks that stood at kickoff; voided and pushed props stay out."""
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT result, COUNT(*) FROM results WHERE season=? AND week BETWEEN ? AND ? GROUP BY result", (season, *weeks)).fetchall()
        counts = dict(rows)
        return {"wins": counts.get("Won", 0), "losses": counts.get("Lost", 0), "pushes": counts.get("Push", 0)}

    def view(self, season, week):
        batches = self.batches(season, week)
        if not batches:
            return None
        results = self.results(season, week)
        picks = []
        for pick in in_force(batches):
            result = results.get(self.key(pick), {"result": "Pending", "actual": None})
            label = "to score a touchdown" if pick["stat"] == "touchdowns" else f"{pick['side'].lower()} {pick['line']:g} {STATS[pick['stat']][0]}"
            picks.append({**{k: pick[k] for k in ("player", "team", "opponent", "eventId", "kickoff", "price", "chance", "chanceWithoutIncentive", "implied",
                                                  "margin_removed", "reason", "incentives", "issuedAt")}, "bet": label, "book": BOOK, **result})
        return {"picks": picks, "updatedAt": batches[-1]["issuedAt"], "status": "experimental",
                "record": self.record(season, (1, 18) if week <= 18 else (19, 22))}


def player_directory(players, frame, season):
    """Name and current team to identity; an ambiguous name is dropped rather than guessed."""
    espn = {p["gsis_id"]: str(p["espn_id"]).removesuffix(".0") if p.get("espn_id") else None for p in players}
    latest = frame[frame.season.eq(season)].groupby("player_id").tail(1)
    found, clash = {}, set()
    for row in latest.itertuples():
        key = person(row.player_display_name), row.team
        clash.update({key} if key in found else ())
        found[key] = {"pid": row.player_id, "position": row.position, "espn_id": espn.get(row.player_id)}
    return {key: value for key, value in found.items() if key not in clash}


def missing_team_games(frame, dataset, season, week):
    """Completed earlier games whose player lines are not published yet."""
    published = set(frame.loc[frame.season.eq(season), ["week", "team"]].itertuples(index=False, name=None))
    return [(g["week"], g[side]) for g in all_games(dataset) if g["season"] == season and g["week"] < week and g.get("home_score") is not None
            for side in ("home_team", "away_team") if (g["week"], g[side]) not in published]


class PropService:
    def __init__(self, state_dir, model_path=ROOT / "data/models/props-2026.json", incentive_dir=ROOT / "data/incentives", get=None):
        self.state, self.get = Path(state_dir), get or fetch
        self.book, self.model_path, self.incentive_dir = PropBook(self.state / "props.sqlite3"), Path(model_path), Path(incentive_dir)

    def player_file(self, season, now, again=False):
        """One download a day per season, unless that copy turned out to lack a finished game."""
        path = self.state / "props" / f"players-{season}-{now.date().isoformat()}.csv"
        if again or not path.is_file():
            data = self.get(PLAYER_FILES.format(season))
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_bytes(data)
            temporary.replace(path)
        return path

    def refresh(self, season, week, dataset, batches, games, now=None):
        """Price, estimate and save a new list for games that have not started."""
        now = now or datetime.now(timezone.utc)
        forecasts = {}
        for batch in batches:
            if batch.get("season") == season and batch.get("week") == week and batch.get("issued_at"):
                for row in batch["forecast"]:
                    if row.get("spread_projection") and row.get("total_projection"):
                        forecasts[str(row["espn_id"])] = row
        upcoming = [g for g in games if g["state"] == "pre" and timestamp(g["kickoff"]) > now and str(g["event_id"]) in forecasts]
        if not upcoming or not self.model_path.is_file():
            return None
        paths = [self.player_file(year, now) for year in (season - 1, season)]
        frame = load_players(paths)
        if missing_team_games(frame, dataset, season, week):
            paths[-1] = self.player_file(season, now, again=True)
            frame = load_players(paths)
        missing = missing_team_games(frame, dataset, season, week)
        if missing:
            raise ValueError(f"Player statistics still lack {len(missing)} completed team games")
        # nflverse numbers postseason games 19 to 22, matching this project's playoff weeks.
        history, directory = UsageHistory(frame), player_directory(dataset["players"], frame, season)
        incentive_path, incentives = self.incentive_dir / f"{season}.json", {}
        if incentive_path.is_file():
            for entry in read_json(incentive_path)["incentives"]:
                incentives.setdefault((person(entry["player"]), normalize_team(entry["team"])), []).append(entry)
        links = {}
        for group in json.loads(self.get(f"{ODDS}/football/nfl?marketFilterId=def&preMatchOnly=true&lang=en")):
            for event in group.get("events", []):
                names = {c["home"]: c["name"] for c in event.get("competitors", [])}
                links[(names.get(True), names.get(False))] = event["link"]
        model, rows, skipped, priced = read_json(self.model_path)["model"], [], {}, 0

        def load(game):
            link = links.get((game["home_name"], game["away_name"]))
            if not link:
                return game, None, None
            return game, json.loads(self.get(f"{ODDS}{link}?lang=en")), json.loads(self.get(f"{ESPN}/summary?event={game['event_id']}"))
        with ThreadPoolExecutor(max_workers=3) as pool:
            loaded = list(pool.map(load, upcoming))
        for game, odds, summary in loaded:
            events = [e for group in odds or [] for e in group.get("events", [])]
            quotes = [q for e in events if not e.get("live") for q in parse_quotes(e)]
            if not quotes:
                continue
            priced += 1
            injuries = {}
            for team in summary.get("injuries", []):
                for injury in team.get("injuries", []):
                    injuries[str(injury["athlete"].get("id") or "")] = injuries[person(injury["athlete"]["displayName"])] = injury.get("status")
            injuries.pop("", None)
            found, missed = estimate(model, history, directory, quotes, game, forecasts[str(game["event_id"])], injuries, incentives, season, week)
            rows += found
            for reason, count in missed.items():
                skipped[reason] = skipped.get(reason, 0) + count
        if not priced:
            # A sportsbook outage says nothing about the saved picks, so they stay as they are.
            return None
        issued = datetime.now(timezone.utc)
        rows = [r for r in rows if timestamp(r["kickoff"]) > issued]
        batch = {"issuedAt": issued.isoformat(), "picks": choose(rows), "gamesPriced": priced, "gamesUpcoming": len(upcoming), "considered": len(rows), "skipped": skipped,
                 "sources": {"odds": ODDS, "model_sha256": sha256(self.model_path), "players": {p.name: sha256(p) for p in paths}}}
        self.book.save(season, week, batch)
        return batch
