"""The dashboard with a Cards tab for uploading, confirming and scoring a parlay card. It always listens on this computer alone.

It is separate from the dashboard's own server so that deploying the dashboard can never publish photo reading. Games and
props are read from the hosted tracker, or from one saved week; nothing here makes a forecast.
"""
import base64
import binascii
from datetime import datetime, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from pathlib import Path
import ssl
import threading
import time
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPSHandler, Request, build_opener, install_opener, urlopen

from .card_reader import MEDIA_TYPES, ReadError, read_board, read_card, read_progressive, recognize
from .cards import CardError, score, suspect_rows, validate
from .longshots import compare, validate_offers
from .progressive import score_progressive, validate_progressive
from .storage import read_json, write_new

log = logging.getLogger(__name__)
HOSTED_FEED = "https://johnnyd-ai-api.azurewebsites.net/nfl/live-week.json"
PAGE = Path(__file__).with_name("card_page.html")
LOGO_TYPES = {".png": "image/png", ".svg": "image/svg+xml"}
MAX_BODY, MAX_IMAGES = 24_000_000, 4


def use_certificates():
    """Python from python.org on a Mac ships without root certificates; use certifi's so checks stay on."""
    if ssl.create_default_context().cert_store_stats()["x509_ca"]:
        return
    try:
        import certifi
    except ImportError:
        log.warning('No root certificates found: pip install -e ".[cards]"')
        return
    install_opener(build_opener(HTTPSHandler(context=ssl.create_default_context(cafile=certifi.where()))))


class Forecasts:
    """This week's saved forecasts, from the hosted tracker or a saved file. Reading them never makes a new forecast."""
    def __init__(self, source):
        self.source, self.value, self.read_at, self.lock = str(source), None, 0, threading.Lock()

    def get(self):
        with self.lock:
            if self.value is None or time.monotonic() - self.read_at > 60:
                if self.source.startswith("https://"):
                    value = json.loads(self.hosted(urlsplit(self.source).path.rsplit("/", 1)[-1]))
                else:
                    value = read_json(self.source)
                if not value["queries"]["matchups"]["rows"]:
                    raise ValueError("No games in the forecast feed")
                self.value, self.read_at = value, time.monotonic()
            return self.value

    def hosted(self, name):
        """Bytes of one file beside the hosted feed."""
        address = self.source.rsplit("/", 1)[0] + "/" + name
        with urlopen(Request(address, headers={"User-Agent": "NoFunLeaguePredictor/4.0"}), timeout=90) as response:
            return response.read()

    def dashboard(self, route, week=None):
        """What the Games and Props tabs ask for. A saved file only has its own week."""
        if not self.source.startswith("https://"):
            value = self.get()
            if route != "live-week.json" or week not in (None, value["period"]["week"]):
                raise CardError("Only the saved week is available")
            return json.dumps(value).encode()
        return self.hosted(route + (f"?week={week}" if route == "live-week.json" and week else ""))


def images_from(body):
    images = body.get("images")
    if not isinstance(images, list) or not 1 <= len(images) <= MAX_IMAGES:
        raise CardError(f"Add between 1 and {MAX_IMAGES} photos")
    result = []
    for image in images:
        if not isinstance(image, dict) or image.get("type") not in MEDIA_TYPES or not isinstance(image.get("data"), str):
            raise CardError("Photos must be JPEG, PNG or WebP")
        try:
            base64.b64decode(image["data"], validate=True)
        except (binascii.Error, ValueError) as error:
            raise CardError("A photo did not upload correctly") from error
        result.append((image["type"], image["data"]))
    return result


def usable(path):
    """Saved cards this page can open; the parlay command's older one-line-per-row files are left out."""
    try:
        card = read_json(path)
        return "offers" in card or all("sides" in row for row in card["rows"])
    except (OSError, ValueError, KeyError, TypeError):
        return False


class CardHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, forecasts, cards_dir, state_dir, web="web/dist", logos="assets/team-logos", reader=read_card, board_reader=read_board, progressive_reader=read_progressive, recognizer=recognize, **kwargs):
        self.forecasts, self.cards_dir, self.state_dir = forecasts, Path(cards_dir), Path(state_dir)
        self.web, self.logos = Path(web), Path(logos)
        self.readers = {"card": reader, "board": board_reader, "progressive": progressive_reader}
        self.recognizer = recognizer
        super().__init__(*args, **kwargs)

    def reply(self, value, status=200, kind="application/json; charset=utf-8", policy=True):
        data = value if isinstance(value, bytes) else json.dumps(value, allow_nan=False).encode()
        self.send_response(status)
        for name, text in (("Content-Type", kind), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff")):
            self.send_header(name, text)
        self.send_header("Content-Security-Policy", ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; "
                                                     "img-src blob:; " if policy else "") + "frame-ancestors 'self'")
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        """Refuse other sites and DNS tricks: photo reading spends money."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (origin is None or origin in {"http://" + h for h in hosts})

    def saved(self):
        return sorted(p.name for p in self.cards_dir.glob("*.json") if usable(p))

    def do_GET(self):
        if not self.local():
            return self.reply({"error": "Not allowed"}, 403)
        address = urlsplit(self.path)
        route, query = address.path, parse_qs(address.query)
        if route == "/cards/":
            return self.reply(PAGE.read_bytes(), kind="text/html; charset=utf-8")
        if route == "/cards/api/saved":
            return self.reply({"cards": self.saved()})
        if route == "/":
            return self.home(query)
        if route in ("/live-week.json", "/performance.json", "/api/refresh"):
            week = query.get("week", [""])[0]
            try:
                return self.reply(self.forecasts.dashboard(route[1:], int(week) if week.isascii() and week.isdigit() else None))
            except Exception:
                log.exception("Dashboard data unavailable")
                return self.reply({"error": "Dashboard data is unavailable; try again shortly"}, 503)
        if route.startswith("/team-logos/"):
            logo = self.logos / route.rsplit("/", 1)[-1]
            if logo.suffix in LOGO_TYPES and logo.is_file():
                return self.reply(logo.read_bytes(), kind=LOGO_TYPES[logo.suffix])
        return self.reply({"error": "Not found"}, 404)

    def home(self, query):
        """The built dashboard, told that its Cards tab works here."""
        page = self.web / "index.html"
        if not page.is_file():
            return self.reply(b"Build the dashboard first: cd web && npm install && npm run build", 503, "text/plain; charset=utf-8", False)
        if not query.get("week"):
            try:
                week = self.forecasts.get()["period"]["week"]
            except Exception:
                log.exception("Current week unavailable")
            else:
                # The dashboard needs the week in its address to switch tabs in place.
                view = query.get("page", [""])[0]
                self.send_response(302)
                self.send_header("Location", "/?" + (f"page={view}&" if view in ("props", "performance", "cards") else "") + f"week={week}&view=1&tab=dashboard")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
        return self.reply(page.read_bytes().replace(b"<head>", b'<head><meta name="nfl-cards" content="local">', 1), kind="text/html; charset=utf-8", policy=False)

    def do_POST(self):
        if self.path == "/api/refresh" and self.local():
            self.close_connection = True
            return self.reply({"error": "Updates run on the hosted tracker"}, 503)
        if not self.local() or self.headers.get("Content-Type") != "application/json":
            return self.reply({"error": "Not allowed"}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= MAX_BODY:
            self.close_connection = True
            return self.reply({"error": "Those photos are too large"}, 413)
        try:
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise CardError("Unreadable request")
            action = {"/cards/api/read": self.read, "/cards/api/open": self.open, "/cards/api/score": self.score}.get(self.path)
            if action is None:
                return self.reply({"error": "Not found"}, 404)
            return self.reply(action(body))
        except (CardError, ReadError) as error:
            return self.reply({"error": str(error)}, 422)
        except json.JSONDecodeError:
            return self.reply({"error": "Unreadable request"}, 400)
        except Exception:
            log.exception("Card request failed")
            return self.reply({"error": "Something went wrong; nothing was scored"}, 500)

    def feed(self):
        try:
            return self.forecasts.get()
        except Exception as error:
            log.exception("Forecasts unavailable")
            raise CardError("This week's forecasts are unavailable; try again shortly") from error

    def draft(self, card):
        if "offers" in card:
            return {"board": card, "week": self.feed()["period"]["week"]}
        if "jackpot" in card:
            return {"progressive": card, "week": self.feed()["period"]["week"]}
        return {"card": card, "suspect": suspect_rows(card), "week": self.feed()["period"]["week"]}

    def read(self, body):
        kind = body.get("kind", "auto")
        if kind not in ("auto", *self.readers):
            raise CardError("Say what kind of card this is")
        images, feed = images_from(body), self.feed()
        reader = self.readers[self.recognizer(images) if kind == "auto" else kind]
        return self.draft(reader(images, feed))

    def open(self, body):
        if body.get("name") not in self.saved():
            raise CardError("That saved card was not found")
        return self.draft(read_json(self.cards_dir / body["name"]))

    def score(self, body):
        if body.get("confirmed") is not True:
            raise CardError("Confirm the card before scoring it")
        feed = self.feed()
        if "board" in body:
            card = {"season": feed["period"]["season"], "week": feed["period"]["week"], **validate_offers(body["board"])}
            result = compare(card, feed, state_dir=self.state_dir)
        elif "progressive" in body:
            card = validate_progressive(body["progressive"], feed)
            result = score_progressive(card, feed)
        else:
            card = validate(body.get("card"), feed)
            result = score(card, feed)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        write_new(self.cards_dir / "scored" / f"{card['season']}-week{card['week']}-{stamp}.json", {"card": card, "result": result})
        return result

    def log_message(self, *args):
        log.info(*args)


def serve_cards(feed=HOSTED_FEED, port=4180, cards_dir="work/cards", state_dir="work/tracker", web="web/dist", logos="assets/team-logos"):
    use_certificates()
    server = ThreadingHTTPServer(("127.0.0.1", port), partial(CardHandler, forecasts=Forecasts(feed), cards_dir=cards_dir, state_dir=state_dir,
                                                                       web=web, logos=logos))
    print(f"Dashboard with card checker, on this computer only: http://127.0.0.1:{port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
