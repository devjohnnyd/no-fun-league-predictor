"""One numbering for the whole season: weeks 1-18, then 19-22 for the playoff rounds, as nflverse numbers them."""
from urllib.parse import urlencode

LAST_REGULAR, LAST_WEEK = 18, 22
ROUNDS = {19: "Wild Card", 20: "Divisional", 21: "Conference Championships", 22: "Super Bowl"}
ROUND_GAMES = {19: 6, 20: 4, 21: 2, 22: 1}
POSTSEASON_TABLES = ("schedule", "team_games", "qb_games", "snaps", "injuries", "ngs", "kicks")
SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"


def valid_week(week):
    return isinstance(week, int) and not isinstance(week, bool) and 1 <= week <= LAST_WEEK


def is_playoff(week):
    return week > LAST_REGULAR


def week_label(week):
    return ROUNDS.get(week, f"Week {week}")


def scoreboard_scopes(week):
    """ESPN season type and week. It has listed the Super Bowl under postseason week 5 and, for 2026, week 4."""
    if not is_playoff(week):
        return [(2, week)]
    return [(3, 5), (3, 4)] if week == LAST_WEEK else [(3, week - LAST_REGULAR)]


def is_super_bowl(event):
    notes = [note.get("headline") or "" for competition in event.get("competitions", []) for note in competition.get("notes", [])]
    return any(note.startswith("Super Bowl") for note in notes)


def load_scoreboard(season, week, load):
    """`load(url)` returns (payload, receipt). The season, type and week in the answer must match the request."""
    if not valid_week(week):
        raise ValueError("Invalid NFL week")
    for kind, number in scoreboard_scopes(week):
        payload, receipt = load(SCOREBOARD + "?" + urlencode({"dates": season, "seasontype": kind, "week": number, "limit": 1000}))
        if week == LAST_WEEK:
            # The Pro Bowl shares these weeks, so only the game named Super Bowl counts.
            payload = {**payload, "events": [e for e in payload.get("events", []) if is_super_bowl(e)]}
            if not payload["events"]:
                continue
        found = payload.get("season") or {}
        if found.get("year") != season or (payload.get("week") or {}).get("number") != number or (is_playoff(week) and found.get("type") != 3):
            raise ValueError("Provider returned a different season/week")
        if is_playoff(week) and len(payload.get("events", [])) != ROUND_GAMES[week]:
            raise ValueError(f"{week_label(week)} schedule is incomplete")
        return payload, receipt
    raise ValueError("Super Bowl is not on the provider's schedule")


def row_week(row):
    """Compact snap rows begin with a game id such as 2025_19_GB_CHI; dictionaries carry the week or a game id."""
    if isinstance(row, dict) and row.get("week") is not None:
        return int(row["week"])
    return int((row["game_id"] if isinstance(row, dict) else row[0]).split("_")[1])


def split_postseason(dataset):
    """Move playoff rows into their own section so no regular-season feature, fit or record can see them."""
    result = {**dataset, "postseason": {}}
    for table in POSTSEASON_TABLES:
        result[table] = [row for row in dataset[table] if not is_playoff(row_week(row))]
        result["postseason"][table] = [row for row in dataset[table] if is_playoff(row_week(row))]
    return result


def dataset_for(dataset, season, week):
    """Regular-season weeks get the dataset untouched. A playoff round also sees that season's playoff games."""
    if not dataset or not is_playoff(week):
        return dataset
    extra, result = dataset.get("postseason") or {}, dict(dataset)
    for table in POSTSEASON_TABLES:
        rows = [row for row in extra.get(table, []) if (row["season"] if isinstance(row, dict) and "season" in row else
                                                       int((row["game_id"] if isinstance(row, dict) else row[0]).split("_")[0])) == season]
        result[table] = [*dataset[table], *rows]
    return result


def all_games(dataset):
    """Every scheduled game, playoffs included, for calendars and polling only."""
    return [*(dataset or {}).get("schedule", []), *((dataset or {}).get("postseason") or {}).get("schedule", [])]
