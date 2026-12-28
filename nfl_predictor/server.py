"""Small same-origin scoreboard server for the portable dashboard."""
from datetime import datetime, time as dt_time, timedelta, timezone
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import threading
import time
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .dashboard import week_payload
from .features import normalize_team
from .locks import LockError, PickLocks, check_password
from .sources import games_from_scoreboard
from .freshness import timestamp
from .storage import read_json, sha256
from .weeks import LAST_REGULAR, LAST_WEEK, all_games, dataset_for, is_playoff, load_scoreboard, valid_week

log = logging.getLogger(__name__)
EASTERN = ZoneInfo("America/New_York")
# Visitor-triggered input checks reuse the day's fitted model; each one also saves a revision batch.
STALE_CONTEXT_SECONDS = 2 * 3600


def week_kickoffs(dataset, season):
    """Kickoffs by week, playoffs included once known, from the dataset schedule's Eastern game times."""
    weeks = {}
    for game in all_games(dataset):
        if game.get("season") != season or not valid_week(int(game.get("week") or 0)) or not game.get("gameday"):
            continue
        kickoff = datetime.fromisoformat(f"{game['gameday']}T{game.get('gametime') or '00:00'}").replace(tzinfo=EASTERN)
        weeks.setdefault(int(game["week"]), []).append(kickoff)
    return weeks


def current_week(dataset, season, now=None):
    """A week stays current until 6 AM Eastern on the Tuesday after its last game."""
    now = now or datetime.now(timezone.utc)
    weeks = week_kickoffs(dataset, season)
    for week in sorted(weeks):
        last = max(weeks[week]).date()
        tuesday = last + timedelta(days=(1 - last.weekday()) % 7 or 7)
        if now < datetime.combine(tuesday, dt_time(6), EASTERN):
            return week
    last = max(weeks) if weeks else 1
    # A finished round leads to the next one even before its matchups are published.
    return min(last + 1, LAST_WEEK) if last >= LAST_REGULAR else last


def fetch_week(season, week):
    def load(url):
        with urlopen(Request(url, headers={"User-Agent": "NoFunLeaguePredictor/4.0"}), timeout=20) as response:
            content = response.read()
        return json.loads(content), (url, content)
    payload, (url, content) = load_scoreboard(season, week, load)
    fetched = datetime.now(timezone.utc).isoformat()
    games = games_from_scoreboard(payload)
    from zoneinfo import ZoneInfo
    from .freshness import timestamp
    for game in games:
        game["season"], game["week"] = season, week
        game["slate_eligible"] = timestamp(game["kickoff"]).astimezone(ZoneInfo("America/New_York")).weekday() in (6, 0)
    return {"season": season, "week": week, "retrieved_at": fetched, "games": games,
            "scoreboard_source": {"url": url, "retrieved_at": fetched, "status": "ok", "sha256": hashlib.sha256(content).hexdigest()}}


class WeekFeed:
    def __init__(self, season, week, metadata, batches, dataset=None, ttl=30, card=None, line_tracker=None, locks=None, inputs=None, props=None, playoffs=None):
        if not 2022 <= season <= datetime.now(timezone.utc).year + 1 or not valid_week(week):
            raise ValueError("Invalid NFL season/week")
        self.season, self.week = season, week
        self.metadata, self.batches, self.dataset = metadata, batches, dataset_for(dataset, season, week)
        self.playoff = is_playoff(week)
        self.card = card
        self.line_tracker = line_tracker
        self.locks, self.inputs, self.props, self.playoffs = locks, inputs, props, playoffs
        self.strict_slate = dataset is not None
        if self.playoff:
            # Matchups fill in as earlier rounds finish, so there is no fixed slate to compare with yet.
            self.expected_games = {}
        elif dataset is not None:
            self.expected_games = {str(g["espn"]): (g["home_team"], g["away_team"])
                                   for g in dataset["schedule"] if g["season"] == season and g["week"] == week and g.get("espn")}
        else:
            prefix = f"{season}_{week:02d}_"
            self.expected_games = {str(g["espn_id"]): (g["home"], g["away"])
                                   for batch in batches for g in batch["forecast"]
                                   if g.get("game_id", "").startswith(prefix) or
                                   (batch.get("season"), batch.get("week")) == (season, week)}
        if not self.expected_games and not self.playoff:
            raise ValueError("No schedule or saved forecast identities for this season/week")
        self.ttl, self.cached, self.updated = ttl, None, 0.
        self.lock = threading.Lock()
        self.soon_lock, self.updating = threading.Lock(), None

    def get(self, force=False):
        """Current scores; `force` fetches even when the last ones are recent, without holding up get_soon."""
        with self.lock:
            if force or self.cached is None or not self.updated or time.monotonic() - self.updated >= self.ttl:
                manifest = fetch_week(self.season, self.week)
                actual = {str(g["event_id"]): (normalize_team(g["home"]), normalize_team(g["away"])) for g in manifest["games"]}
                missing = self.expected_games.keys() - actual.keys()
                extra = actual.keys() - self.expected_games.keys()
                if not self.playoff and (missing or (self.strict_slate and extra) or len(actual) != len(manifest["games"])):
                    raise ValueError("Incomplete or conflicting weekly score feed; retaining the last complete slate")
                if not self.playoff and any(actual[event] != teams for event, teams in self.expected_games.items()):
                    raise ValueError("Weekly score feed team identity changed")
                result = week_payload(manifest, self.metadata, self.batches, self.dataset, self.card)
                if self.line_tracker:
                    result = self.line_tracker.enrich(result, manifest, self.batches)
                if self.props:
                    result["queries"]["matchups"]["props"] = self.weekly_props(manifest)
                if self.playoff and self.playoffs:
                    result["queries"]["matchups"].update(self.playoffs(self.week, result["queries"]["matchups"]["rows"]))
                # Forecast-only feeds may initially omit an unforecasted game.
                # Allow growth when it returns, while protecting all seen games.
                # The browser independently checks its full reviewed slate.
                self.expected_games = actual
                self.cached, self.updated = result, time.monotonic()
            cached = self.cached
        # Locks are read per request so a new lock appears without refetching scores.
        return self.locks.enrich(cached, self.inputs() if self.inputs else None) if self.locks else cached


    def get_soon(self, wait=1.5, oldest=180):
        """What a visitor sees: fresh scores if they arrive promptly, otherwise the last ones, which carry their own time.

        Scores older than `oldest` seconds, and results of a finished analysis, are always worth waiting for.
        """
        age = time.monotonic() - self.updated
        if self.cached is None or not self.updated or age < self.ttl or age > oldest:
            return self.get()
        with self.soon_lock:
            if self.updating is None or not self.updating.is_alive():
                self.updating = threading.Thread(target=self.update_quietly, daemon=True, name=f"nfl-week-{self.week}-scores")
                self.updating.start()
            updating = self.updating
        updating.join(wait)
        cached = self.cached
        return self.locks.enrich(cached, self.inputs() if self.inputs else None) if self.locks else cached

    def update_quietly(self):
        try:
            self.get()
        except Exception:
            log.exception("Week %s score update failed; visitors keep the last scores", self.week)

    def weekly_props(self, manifest):
        """Props never block scores: a grading failure keeps the saved list and is retried on the next refresh."""
        try:
            self.props.settle(self.season, self.week, manifest["games"])
        except Exception:
            log.exception("Prop grading failed")
        try:
            return self.props.view(self.season, self.week)
        except Exception:
            log.exception("Prop list unavailable")
            return None


def playoff_record(rows):
    """Wins, losses and pushes for the first saved pick of each type, counted apart from the regular season."""
    record = []
    for kind, label, value in (("winner", "Winners", lambda r: r.get("originalCorrect")), ("spread", "Spreads", lambda r: (r.get("marketSpread") or {}).get("correct")),
                               ("total", "Totals", lambda r: (r.get("marketTotal") or {}).get("correct"))):
        results = [value(row) for row in rows]
        market = {"spread": "marketSpread", "total": "marketTotal"}.get(kind)
        pushes = sum(bool((row[market].get("originalPick")) and row[market].get("actualOutcome") == "Push") for row in rows if row.get(market)) if market else 0
        record.append({"kind": kind, "label": label, "wins": results.count(True), "losses": results.count(False), "pushes": pushes})
    return record


class SeasonFeeds:
    def __init__(self, season, week, metadata_path, batch_paths, dataset_path, card_path, state_dir, history_bundles, staff_seed):
        from .line_tracking import LineTracker
        from .refresh_job import AnalysisRefresh
        self.season, self.week = season, week
        self.metadata_path, self.staff_seed = metadata_path, staff_seed
        self.metadata, self.dataset = read_json(metadata_path), read_json(dataset_path) if dataset_path else None
        batch_paths = list(batch_paths)
        self.batches = [read_json(path) for path in batch_paths]
        self.batch_sources = [{"label":Path(path).name,"sha256":sha256(path)} for path in batch_paths]
        self.card_path = card_path
        self.state_dir = Path(state_dir)
        self.line_tracker = LineTracker(self.state_dir / "lines.sqlite3")
        self.locks = PickLocks(self.state_dir / "locks.sqlite3")
        from .props import PropService
        self.props = PropService(self.state_dir)
        # Reload immutable revisions from earlier local refresh sessions.
        latest_dataset = None
        for path in sorted((self.state_dir / "refreshes").glob("*/release/forecast.json")):
            self.batches.append(read_json(path))
            self.batch_sources.append({"label":path.relative_to(self.state_dir).as_posix(),"sha256":sha256(path)})
            refreshed_dataset, expected = path.parents[1] / "dataset.json.gz", None
            reference = path.parents[1] / "dataset-reference.json"
            if reference.is_file():
                pointer = read_json(reference)
                refreshed_dataset, expected = (self.state_dir / "refreshes" / pointer["path"]).resolve(), pointer["sha256"]
                if not refreshed_dataset.is_relative_to((self.state_dir / "refreshes").resolve()):
                    raise ValueError("Saved forecast dataset reference failed integrity verification")
            if refreshed_dataset.is_file():
                latest_dataset = (refreshed_dataset, expected)
        # Only the newest dataset is used, so verify and parse just that one; startup time must not grow with revisions.
        if latest_dataset:
            refreshed_dataset, expected = latest_dataset
            if expected and hashlib.sha256(refreshed_dataset.read_bytes()).hexdigest() != expected:
                raise ValueError("Saved forecast dataset reference failed integrity verification")
            self.dataset = read_json(refreshed_dataset)
        self.feeds, self.lock = {}, threading.RLock()
        self.refresh = AnalysisRefresh(self, history_bundles, self.state_dir / "refreshes")
        from .automation import WeeklyAutomation
        self.automation = WeeklyAutomation(self, self.state_dir / "preparation.sqlite3")
        from .market_collection import MarketCollection
        self.market_collection = MarketCollection(self, self.state_dir / "market-collection.sqlite3")
        from .performance import SeasonPerformance
        self.performance_feed = SeasonPerformance(self)

    def warm(self):
        """Do the slow first reads before visitors arrive. Every step is optional: a failure only leaves a slower first load."""
        for name, step in (("line history", lambda: self.line_tracker.prepare(self.season, self.current_week())), ("current week", lambda: self.feed(self.current_week()).get()),
                           ("season performance", self.performance_feed.get)):
            started = time.monotonic()
            try:
                step()
                log.info("Warmed %s in %.1fs", name, time.monotonic() - started)
            except Exception:
                log.exception("Could not warm %s", name)

    def feed(self, week):
        if not valid_week(week):
            raise ValueError("Invalid NFL week")
        with self.lock:
            if week not in self.feeds:
                card_directory = self.card_path.parent if self.card_path else Path("data/cards")
                card_path = self.card_path if week == self.week and self.card_path else card_directory / f"{self.season}-week{week}.json"
                card = read_json(card_path) if card_path.is_file() else None
                result = WeekFeed(self.season, week, self.metadata, self.batches, self.dataset, card=card, line_tracker=self.line_tracker,
                                  locks=self.locks, inputs=lambda week=week: self.latest_inputs(week), props=self.props.book, playoffs=self.playoff_context)
                result.card_path = card_path if card else None
                self.feeds[week] = result
            return self.feeds[week]

    def current_week(self, now=None):
        return current_week(self.dataset, self.season, now)

    def latest_inputs(self, week):
        """Projected QBs from the last completed input check of this week, keyed by event."""
        status = self.refresh.status
        if status.get("week") != week or not status.get("completedAt"):
            return {}
        return {item["eventId"]: {"checkedAt": status["completedAt"], "qbs": item.get("qbs")}
                for item in status.get("inputs", []) if item.get("qbs")}

    def lock_pick(self, week, event_id, password):
        """Freeze the server's own current view of a game; the browser supplies only which game."""
        check_password(password)
        row = next((r for r in self.feed(week).get()["queries"]["matchups"]["rows"] if r["eventId"] == str(event_id)), None)
        if row is None:
            raise LockError("That game is not on this week's slate.", 404)
        return self.locks.lock(row, self.latest_inputs(week))

    def refresh_if_stale(self, week, now=None):
        """Start a light input check for the current week once the last one is stale; never a full model refit."""
        now = now or datetime.now(timezone.utc)
        if week != self.current_week(now) or not any(k > now for k in week_kickoffs(self.dataset, self.season).get(week, [])):
            return None
        status = self.refresh.status
        if status.get("state") == "running":
            return None
        if status.get("week") == week and status.get("completedAt") and                 (now - timestamp(status["completedAt"])).total_seconds() < STALE_CONTEXT_SECONDS:
            return None
        if self.refresh.cached_models(week, now) is None:
            return None
        return self.refresh.start(week, mode="context")

    def playoff_context(self, week, rows):
        """Bracket chances plus the playoff record through this round. Only earlier rounds are read, so this cannot loop."""
        earlier = []
        for played in range(LAST_REGULAR + 1, week):
            try:
                earlier += self.feed(played).get()["queries"]["matchups"]["rows"]
            except Exception:
                log.exception("Playoff week %s results unavailable", played)
                return {"bracket": self.bracket(), "playoffRecord": None}
        return {"bracket": self.bracket(), "playoffRecord": playoff_record([*earlier, *rows])}

    def bracket(self):
        path = self.state_dir / "bracket.json"
        return read_json(path) if path.is_file() else None

    def refresh_bracket(self, research_path):
        """Resimulate after new results or forecasts; a failure keeps the previous bracket and its own time."""
        from .bracket import build
        from .props import fetch
        with self.lock:
            dataset, batches = self.dataset, list(self.batches)
        result = build(dataset, self.metadata, read_json(research_path)["models"]["v2_baseline"], self.season, batches, fetch)
        temporary = self.state_dir / "bracket.tmp"
        temporary.write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
        temporary.replace(self.state_dir / "bracket.json")
        return result

    def refresh_props(self, week):
        """New prop list from the latest released forecasts; started games keep their earlier picks."""
        with self.lock:
            dataset, batches = self.dataset, list(self.batches)
        batch = self.props.refresh(self.season, week, dataset, batches, fetch_week(self.season, week)["games"])
        if batch:
            self.feed(week).updated = 0
        return batch

    def install(self, dataset, batch, path):
        source = {"label":Path(path).relative_to(self.state_dir).as_posix(),"sha256":sha256(path)}
        with self.lock:
            self.dataset = dataset
            self.batches = [*self.batches, batch]
            self.batch_sources = [*self.batch_sources,source]
            self.feeds = {}


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, feed, logo_dir, **kwargs):
        self.feed, self.logo_dir = feed, Path(logo_dir).resolve()
        super().__init__(*args, **kwargs)

    def do_GET(self):
        from urllib.parse import parse_qs, urlsplit
        params = parse_qs(urlsplit(self.path).query)
        try:
            week = int(params.get("week", [self.feed.current_week()])[0])
            if not valid_week(week):
                raise ValueError()
        except ValueError:
            self.send_error(400, "Invalid week")
            return
        route = self.path.split("?", 1)[0]
        if route == "/performance.json":
            try:
                self.send_json(self.feed.performance_feed.get())
            except Exception:
                log.exception("Performance report failed")
                self.send_json({"error":"Performance data unavailable; saved picks are unchanged."},503)
            return
        if route == "/api/refresh":
            self.send_json({**self.feed.refresh.status, "automation": self.feed.automation.status(), "marketCollection": self.feed.market_collection.status()})
            return
        if route.endswith("/live-week.json") or route == "/live-week.json":
            try:
                active = self.feed.feed(week)
                self.feed.refresh_if_stale(week)
                if params.get("refresh") == ["1"]:
                    active.updated = 0
                value, status = active.get(), 200
            except Exception:
                value, status = {"error": "Score provider unavailable; retry later"}, 503
            data = json.dumps(value, separators=(",", ":"), allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if route == "/api/health":
            data = json.dumps({"status": "ok", "season": self.feed.season, "week": self.feed.week}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        super().do_GET()

    def send_json(self, value, status=200):
        data = json.dumps(value, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path not in ("/api/refresh", "/api/lock"):
            self.send_error(404)
            return
        # Refresh can make many external reads; reject cross-site triggers.
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{self.headers.get('Host')}":
            self.send_error(403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= (512 if self.path == "/api/lock" else 128):
                raise ValueError()
            body = json.loads(self.rfile.read(length))
            week = int(body["week"])
            self.feed.feed(week)
            if self.path == "/api/lock":
                try:
                    self.send_json(self.feed.lock_pick(week, str(body["eventId"]), body.get("password")), 201)
                except LockError as error:
                    self.send_json({"error": str(error)}, error.status)
                except Exception:
                    log.exception("Lock failed")
                    self.send_json({"error": "The current game data is unavailable; nothing was locked. Try again shortly."}, 503)
                return
        except (ValueError, KeyError, TypeError, OverflowError, json.JSONDecodeError):
            self.send_error(400)
            return
        self.send_json(self.feed.refresh.start(week, manual=True), 202)

    def translate_path(self, path):
        from urllib.parse import unquote
        route = unquote(path.split("?", 1)[0])
        if route.startswith("/team-logos/"):
            target = (self.logo_dir / route.removeprefix("/team-logos/")).resolve()
            if target.is_relative_to(self.logo_dir) and target.is_file():
                return str(target)
            return str(self.logo_dir / "not-found")
        return super().translate_path(path)

    def list_directory(self, path):
        self.send_error(404, "Not found")
        return None


def serve(web, metadata_path, batch_paths, dataset_path, season, week, host="127.0.0.1", port=4173, logos=None, card_path=None, state_dir="work/tracker", history_bundles=(), staff_seed="archive/session-2026-11-10/enhanced/context.json"):
    web = Path(web).resolve()
    if not (web / "index.html").is_file():
        raise ValueError("Build the dashboard before serving it")
    feed = SeasonFeeds(season, week, metadata_path, batch_paths, dataset_path, card_path, state_dir, history_bundles, staff_seed)
    handler = partial(DashboardHandler, directory=str(web), feed=feed, logo_dir=logos or web / "team-logos")
    server = ThreadingHTTPServer((host, port), handler)
    print(f"NFL dashboard: http://{host}:{port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
