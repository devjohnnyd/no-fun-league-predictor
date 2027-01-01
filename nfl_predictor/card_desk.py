"""Read, confirm and score a card, without any web server. The local page and the hosted one both use this."""
import base64
import binascii
from datetime import datetime, timezone
import logging
from pathlib import Path

from .card_reader import MEDIA_TYPES, read_board, read_card, read_progressive, recognize
from .cards import CardError, score, suspect_rows, validate
from .longshots import compare, validate_offers
from .progressive import score_progressive, validate_progressive
from .storage import read_json, write_new

log = logging.getLogger(__name__)
PAGE = Path(__file__).with_name("card_page.html")
MAX_IMAGES = 4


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


class CardDesk:
    """feed returns this week's saved forecasts. Every method takes and returns plain JSON values."""
    def __init__(self, feed, cards_dir, state_dir, reader=read_card, board_reader=read_board, progressive_reader=read_progressive, recognizer=recognize):
        self.feed, self.cards_dir, self.state_dir = feed, Path(cards_dir), Path(state_dir)
        self.readers = {"card": reader, "board": board_reader, "progressive": progressive_reader}
        self.recognizer = recognizer

    def saved(self):
        return sorted(p.name for p in self.cards_dir.glob("*.json") if usable(p))

    def current(self):
        try:
            return self.feed()
        except Exception as error:
            log.exception("Forecasts unavailable")
            raise CardError("This week's forecasts are unavailable; try again shortly") from error

    def draft(self, card):
        if "offers" in card:
            return {"board": card, "week": self.current()["period"]["week"]}
        if "jackpot" in card:
            return {"progressive": card, "week": self.current()["period"]["week"]}
        return {"card": card, "suspect": suspect_rows(card), "week": self.current()["period"]["week"]}

    def read(self, body):
        kind = body.get("kind", "auto")
        if kind not in ("auto", *self.readers):
            raise CardError("Say what kind of card this is")
        images, feed = images_from(body), self.current()
        reader = self.readers[self.recognizer(images) if kind == "auto" else kind]
        return self.draft(reader(images, feed))

    def open(self, body):
        if body.get("name") not in self.saved():
            raise CardError("That saved card was not found")
        return self.draft(read_json(self.cards_dir / body["name"]))

    def score(self, body):
        if body.get("confirmed") is not True:
            raise CardError("Confirm the card before scoring it")
        feed = self.current()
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
