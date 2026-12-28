"""Append-only pregame market observations and exact-line model selections."""
from datetime import datetime, timezone
from contextlib import closing, nullcontext
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time

from .freshness import timestamp
from .totals import line_analysis, spread_analysis, total_forecasts


log = logging.getLogger(__name__)
VIEWS_VERSION = 1
MARKET_TABLES = {"total": "observations", "spread": "spread_observations"}
MARKET_SIDES = {"total": ("Over", "Under"), "spread": ("Home", "Away")}
OBSERVATION_COLUMNS = "season week event home away book book_id line observed_at url source_sha256 analysis forecast_issued_at".split()


class MarketHistory:
    """One game's observations, folded in time order without keeping every unchanged check."""
    def __init__(self):
        self.count, self.first, self.picked = 0, {}, {}
        self.changed, self.signatures, self.last = [], {}, {}
        self.order, self.teams = None, set()

    def add(self, item):
        book, analysis = item["book_id"], item["analysis"]
        self.order = item["observed_at"], book
        self.teams.add((item["home"], item["away"]))
        self.first.setdefault(book, item)
        if analysis:
            self.picked.setdefault(analysis["lean"], (self.count, item))
        signature = item["line"], analysis, item["forecast_issued_at"]
        if self.signatures.get(book) != signature:
            self.changed.append((self.count, item))
        self.signatures[book], self.last[book] = signature, (self.count, item)
        self.count += 1

    def dump(self):
        """A copy taken under the week's lock: rows added while it is being written must not appear in it."""
        return {"count": self.count, "first": dict(self.first), "picked": dict(self.picked), "changed": list(self.changed), "last": dict(self.last),
                "order": self.order, "teams": sorted(self.teams)}

    @classmethod
    def restore(cls, saved):
        view = cls()
        view.count, view.first = saved["count"], saved["first"]
        view.picked = {lean: tuple(entry) for lean, entry in saved["picked"].items()}
        view.changed = [tuple(entry) for entry in saved["changed"]]
        view.last = {book: tuple(entry) for book, entry in saved["last"].items()}
        view.signatures = {book: (item["line"], item["analysis"], item["forecast_issued_at"]) for book, (_, item) in view.last.items()}
        view.order, view.teams = tuple(saved["order"]), {tuple(pair) for pair in saved["teams"]}
        return view

    def latest(self):
        return max(self.last.values(), key=lambda entry: entry[0])[1] if self.last else None

    def original(self, outcomes):
        picks = [self.picked[lean] for lean in outcomes if lean in self.picked]
        return min(picks, key=lambda entry: entry[0])[1] if picks else None

    def visible(self):
        """Show real changes and each provider's latest check; raw rows stay in SQL."""
        entries = dict(self.changed) | dict(self.last.values())
        return [dict(entries[index]) for index in sorted(entries)]


class WeekHistory:
    """In-memory view of one week's append-only rows; later reads fetch only rows added since.

    The hosted ledger is on network storage, where rereading every observation for each score
    refresh took longer than the browser waits.
    """
    def __init__(self, table, season, week):
        self.table, self.scope = table, (season, week)
        self.lock = threading.Lock()
        self.games, self.through = {}, None

    def read(self, db, copy=None):
        """Bring the view up to date; the caller holds the lock. A local copy, when given, supplies the first read."""
        if self.through is None and copy is not None:
            self.read(copy)
        # Read before the rows, so rows of other weeks added meanwhile are at worst scanned again.
        newest = db.execute(f"SELECT MAX(rowid) FROM {self.table}").fetchone()[0] or 0
        if self.through is None:
            # The primary-key index locates the week, then rows are read in storage order rather than one seek each.
            low, high = db.execute(f"SELECT MIN(rowid), MAX(rowid) FROM {self.table} WHERE season=? AND week=?", self.scope).fetchone()
            if low is None:
                self.through = newest
                return
            start, rows = low - 1, self.rows(db, low - 1)
        else:
            start, rows = self.through, self.rows(db, self.through)
            # A row imported out of order would change what came first, so fold the whole week again.
            if any(row["event"] in self.games and (row["observed_at"], row["book_id"]) < self.games[row["event"]].order for row in rows):
                self.games, self.through = {}, None
                return self.read(db)
        for row in sorted(rows, key=lambda r: (r["observed_at"], r["book_id"])):
            item = dict(row)
            del item["rowid"]
            item["analysis"] = json.loads(item["analysis"]) if item["analysis"] else None
            self.games.setdefault(item["event"], MarketHistory()).add(item)
        # Later weeks' rows are skipped too, or an older week would rescan all of them on every check.
        self.through = max([start, newest, *(row["rowid"] for row in rows)])

    def rows(self, db, after):
        # The unary plus keeps SQLite on the rowid scan instead of the primary-key index.
        rows = db.execute(f"SELECT rowid AS rowid, * FROM {self.table} WHERE rowid>? AND +season=? AND +week=?", (after, *self.scope))
        return rows.fetchall()


class LineTracker:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock, self.histories = threading.Lock(), {}
        self.selection_lock, self.selections = threading.Lock(), {}
        self.copy_lock, self.copy_directory = threading.Lock(), None
        self.retry_at = 0.
        self.views_path, self.saved_at = self.path.with_name(f"{self.path.stem}-views.json"), None
        with closing(self.connect()) as db, db:
            for table in MARKET_TABLES.values():
                db.execute(f"CREATE TABLE IF NOT EXISTS {table} (season INTEGER, week INTEGER, event TEXT, home TEXT, away TEXT, book TEXT, book_id TEXT, line REAL, observed_at TEXT, url TEXT, source_sha256 TEXT, analysis TEXT, forecast_issued_at TEXT, PRIMARY KEY(season, week, event, book_id, observed_at))")

    def connect(self):
        # Slow network storage can hold a write lock past SQLite's five-second default.
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def copy_locally(self):
        """Keep a local copy for each view's first read; the ledger itself stays the only place rows are written.

        On network storage a first read makes thousands of small requests and took close to a minute; one
        sequential copy takes seconds. SQLite's backup holds a read lock, so the copy is never half-written.
        It is made once: readers may be using it, so it is never replaced.
        """
        with self.copy_lock:
            if self.copy_directory is not None:
                return
            directory = tempfile.TemporaryDirectory(prefix="nfl-lines-")
            with closing(self.connect()) as source, closing(sqlite3.connect(Path(directory.name) / "lines.sqlite3")) as target:
                source.backup(target)
            self.copy_directory = directory

    def connect_copy(self):
        if self.copy_directory is None:
            return None
        db = sqlite3.connect(Path(self.copy_directory.name) / "lines.sqlite3")
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def marker(db, table, rowid):
        """Fingerprint of the last row a saved view covers, so a view is only reused with the ledger it came from."""
        row = db.execute(f"SELECT * FROM {table} WHERE rowid=?", (rowid,)).fetchone()
        return hashlib.sha256(json.dumps(list(row)).encode()).hexdigest() if row else None

    def save_views(self):
        """Save what the views worked out. This is only a shortcut for the next start; the ledger remains the record."""
        with self.lock:
            histories = dict(self.histories)
        weeks, selections = [], []
        with closing(self.connect()) as db:
            for (table, season, week), view in sorted(histories.items()):
                with view.lock:
                    if view.through is None:
                        continue
                    view.read(db)
                    weeks.append({"table": table, "season": season, "week": week, "through": view.through, "marker": self.marker(db, table, view.through),
                                  "games": {event: game.dump() for event, game in view.games.items()}})
            with self.selection_lock:
                for (table, season), (through, best) in self.selections.items():
                    selections.append({"table": table, "season": season, "through": through, "marker": self.marker(db, table, through), "best": [[*key, *value] for key, value in best.items()]})
            text = json.dumps({"version": VIEWS_VERSION, "weeks": weeks, "selections": selections}, separators=(",", ":"))
        # Two servers overlap briefly during a deployment, so each writes its own file and then swaps it in whole.
        handle, name = tempfile.mkstemp(dir=self.path.parent, prefix=self.views_path.name)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                file.write(text)
            os.replace(name, self.views_path)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise
        self.saved_at = time.monotonic()

    def load_views(self):
        """Start from saved views where the ledger still holds the row they end on; anything else is worked out again."""
        if not self.views_path.is_file():
            return
        saved = json.loads(self.views_path.read_text(encoding="utf-8"))
        if saved.get("version") != VIEWS_VERSION:
            return
        with closing(self.connect()) as db:
            for item in saved["weeks"]:
                key = item["table"], item["season"], item["week"]
                if key[0] not in MARKET_TABLES.values() or self.marker(db, key[0], item["through"]) != item["marker"]:
                    continue
                view = WeekHistory(*key)
                view.games, view.through = {event: MarketHistory.restore(game) for event, game in item["games"].items()}, item["through"]
                with self.lock:
                    self.histories.setdefault(key, view)
            for item in saved["selections"]:
                table = item.get("table", "observations")  # Files saved before spreads were included name no table.
                if table in MARKET_TABLES.values() and self.marker(db, table, item["through"]) == item["marker"]:
                    with self.selection_lock:
                        self.selections.setdefault((table, item["season"]), (item["through"], {(week, event): (tuple(order), row) for week, event, order, row in item["best"]}))
        self.saved_at = time.monotonic()

    def prepare(self, season, week):
        try:
            self.load_views()
        except Exception:
            log.exception("Saved line views are unusable; reading the ledger instead")
        if any((table, season) not in self.selections or self.history(table, season, week).through is None for table in MARKET_TABLES.values()):
            self.copy_locally()

    def maintain(self, season, weeks, every=900):
        """Upkeep between line checks. After a failure it rests, so it cannot keep the ledger busy during games."""
        if time.monotonic() < self.retry_at:
            return
        try:
            self.fill_and_save(season, weeks, every)
        except Exception:
            self.retry_at = time.monotonic() + every
            raise

    def fill_and_save(self, season, weeks, every):
        """Work out at most one unopened week per call, and save now and then, so later starts have little left to read."""
        filled = False
        for week in weeks:
            views = [view for table in MARKET_TABLES.values() if (view := self.history(table, season, week)).through is None]
            if not views:
                continue
            if self.copy_directory is None:
                self.copy_locally()
            copy = self.connect_copy()
            with closing(copy) if copy else nullcontext(), closing(self.connect()) as db:
                for view in views:
                    with view.lock:
                        view.read(db, copy)
                    filled = filled or bool(view.games)
            if filled:
                break
        if filled or self.saved_at is None or time.monotonic() - self.saved_at >= every:
            self.save_views()

    def history(self, table, season, week):
        with self.lock:
            return self.histories.setdefault((table, season, week), WeekHistory(table, season, week))

    def export_rows(self):
        with closing(self.connect()) as db:
            totals = [dict(row) for row in db.execute("SELECT * FROM observations ORDER BY season, week, event, book_id, observed_at")]
            spreads = [dict(row, market="spread") for row in db.execute("SELECT * FROM spread_observations ORDER BY season, week, event, book_id, observed_at")]
            return totals + spreads

    def original_selections(self, season, market="total"):
        """The first directional pick per game, else its first analyzed quote, else its first quote."""
        table, sides = MARKET_TABLES[market], MARKET_SIDES[market]
        with self.selection_lock:
            through, best = self.selections.get((table, season), (0, {}))
            for connect in ((self.connect_copy, self.connect) if not through and self.copy_directory else (self.connect,)):
                with closing(connect()) as db:
                    for row in db.execute(f"SELECT rowid AS rowid, * FROM {table} WHERE rowid>? AND +season=?", (through, season)):
                        through = max(through, row["rowid"])
                        key = row["week"], row["event"]
                        analysis = json.loads(row["analysis"]) if row["analysis"] else None
                        rank = 0 if analysis and analysis.get("lean") in sides else 1 if analysis else 2
                        order = rank, row["observed_at"], row["book_id"]
                        if key not in best or order < best[key][0]:
                            item = dict(row)
                            del item["rowid"]
                            best[key] = order, item
            self.selections[table, season] = through, best
            return [dict(best[key][1]) for key in sorted(best)]

    def import_rows(self, rows):
        with closing(self.connect()) as db, db:
            for row in rows:
                table = MARKET_TABLES[row.get("market", "total")]
                db.execute(f"INSERT OR IGNORE INTO {table} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [row[key] for key in OBSERVATION_COLUMNS])

    def enrich(self, payload, manifest, batches, now=None):
        now = now or datetime.now(timezone.utc)
        markets = (
            ("total", "marketTotal", "totalProjection", "total_projection", line_analysis, MARKET_SIDES["total"]),
            ("spread", "marketSpread", "spreadProjection", "spread_projection", spread_analysis, MARKET_SIDES["spread"]),
        )
        games = {str(game["event_id"]): game for game in manifest["games"]}
        observed = manifest["retrieved_at"]
        receipt = manifest.get("scoreboard_source", {})
        prepared = []
        for market, field, projection_field, projection_key, analyze, outcomes in markets:
            forecasts = total_forecasts(batches, latest=True, projection_key=projection_key)
            for row in payload["queries"]["matchups"]["rows"]:
                game = games[row["eventId"]]
                forecast = forecasts.get(row["eventId"])
                projection = row.get(projection_field)
                issued = row.get("forecastIssuedAt") if projection or market == "total" else None
                if forecast:
                    if (forecast["home"], forecast["away"]) != (row["homeCode"], row["awayCode"]):
                        raise ValueError(f"Market {market} forecast team identity changed")
                    projection, issued = forecast[projection_key], forecast["issued_at"]
                    if timestamp(issued) >= timestamp(game["kickoff"]):
                        raise ValueError(f"Market {market} forecast was issued after kickoff")
                eligible = game["state"] == "pre" and timestamp(observed) <= now < timestamp(game["kickoff"])
                quotes = self.new_quotes(market, row, game, observed, receipt, projection, issued, analyze) if eligible else []
                prepared.append((market, field, row, game, projection, issued, outcomes, eligible, quotes))
        with closing(self.connect()) as db:
            with db:
                for market, *_, quotes in prepared:
                    db.executemany(f"INSERT OR IGNORE INTO {MARKET_TABLES[market]} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", quotes)
            for table, season, week in sorted({(MARKET_TABLES[market], row["season"], row["week"]) for market, _, row, *_ in prepared}):
                history = self.history(table, season, week)
                with history.lock:
                    copy = self.connect_copy() if history.through is None else None
                    with closing(copy) if copy else nullcontext():
                        history.read(db, copy)
            for market, field, row, game, projection, issued, outcomes, eligible, _ in prepared:
                row[field] = self.market_summary(market, row, game, observed, projection, issued, outcomes, eligible)
        return payload

    @staticmethod
    def new_quotes(market, row, game, observed, receipt, projection, issued, analyze):
        can_analyze = projection and issued and len(issued) > 10 and timestamp(issued) <= timestamp(observed)
        result = []
        for quote in game.get(f"{market}_quotes", []):
            line = parse_line(quote["line"], market == "spread")
            if line is None or not quote.get("book"):
                continue
            analysis = analyze(projection, line) if can_analyze else None
            result.append((row["season"], row["week"], row["eventId"], row["homeCode"], row["awayCode"], quote["book"], quote["book_id"], line,
                           observed, receipt.get("url"), receipt.get("sha256"), json.dumps(analysis) if analysis else None,
                           issued if analysis else None))
        return result

    def market_summary(self, market, row, game, observed, projection, issued, outcomes, eligible):
        identity = row["season"], row["week"], row["eventId"]
        spread = market == "spread"
        week = self.history(MARKET_TABLES[market], *identity[:2])
        with week.lock:
            history = week.games.get(row["eventId"]) or MarketHistory()
            if history.teams - {(row["homeCode"], row["awayCode"])}:
                raise ValueError("Tracked market event identity changed")
            latest, picked = history.latest(), history.original(outcomes)
            first = history.first[latest["book_id"]] if latest else None
            count, visible = history.count, history.visible()
        original = picked["analysis"] if picked else None
        actual = actual_value = None
        if game.get("completed") and row["homeScore"] is not None and row["awayScore"] is not None:
            actual_value = row["homeScore"] - row["awayScore"] if spread else row["homeScore"] + row["awayScore"]
            if picked:
                threshold = -picked["line"] if spread else picked["line"]
                actual = outcomes[0] if actual_value > threshold else outcomes[1] if actual_value < threshold else "Push"
        current_quote = eligible and latest and latest["observed_at"] == observed
        return {"selectionId": f"{identity[0]}:{identity[1]}:{identity[2]}:market-{market}",
                "firstObservedLine": first["line"] if first else None, "latestLine": latest["line"] if latest else None,
                "movement": latest["line"] - first["line"] if first else None, "book": latest["book"] if latest else None,
                "observedAt": latest["observed_at"] if latest else None, "quoteStatus": "pregame" if current_quote else "last observed pregame" if latest else "unavailable",
                "analysis": latest["analysis"] if current_quote else None, "projection": projection, "forecastIssuedAt": issued,
                "originalPick": original, "originalLine": picked["line"] if picked else None,
                "originalIssuedAt": picked["observed_at"] if picked else None,
                "actualMargin" if spread else "actualTotal": actual_value, "actualOutcome": actual,
                "correct": original["lean"] == actual if original and actual in outcomes else None,
                "historyObservationCount": count, "history": visible}


def parse_line(value, spread):
    if isinstance(value, bool):
        return None
    if spread and isinstance(value, str):
        value = value.strip().upper().replace("−", "-")
        if value in {"PK", "PICK", "PICK'EM"}:
            value = 0
    try:
        line = float(value)
    except (TypeError, ValueError):
        return None
    if math.isfinite(line) and (line * 2).is_integer() and (-100 < line < 100 if spread else 0 < line < 150):
        return line
    return None
