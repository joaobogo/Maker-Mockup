"""Google Maps search results via Playwright.

There is no free Maps API for "give me every dentist in Porto", so this drives a
real browser: run the search, scroll the results feed until it stops growing,
then read each card. `--details` opens every result for phone/website/coords,
which is accurate but roughly 2s per place.

Google reshuffles its markup regularly. Everything brittle is in SELECTORS
below — if extraction goes empty, that block is the thing to fix.
"""

from __future__ import annotations

import re
from typing import Iterator
from urllib.parse import quote_plus

from ..browser import dismiss_consent, page as browser_page
from ..models import Place
from .base import clean

SELECTORS = {
    "feed": 'div[role="feed"]',
    "card": 'div[role="feed"] > div > div[jsaction]',
    "card_link": 'a[href*="/maps/place/"]',
    "card_rating": 'span[role="img"][aria-label*="star"]',
    "card_website": 'a[data-value="Website"]',
    "card_info": "div.W4Efsd",
    "detail_title": "h1",
    "detail_address": 'button[data-item-id="address"]',
    "detail_phone": 'button[data-item-id^="phone:tel:"]',
    "detail_website": 'a[data-item-id="authority"]',
    "detail_category": 'button[jsaction*="category"]',
    "detail_hours": '[aria-label*="Hours"], div.t39EBf',
}

RATING_RE = re.compile(r"([\d.,]+)\s*stars?\s*([\d.,]+)?")
PHONE_RE = re.compile(r"(\+?\d[\d\s().\-]{7,}\d)")
COORD_RE = re.compile(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)")


def _num(text: str | None) -> float | None:
    if not text:
        return None
    try:
        return float(text.replace(",", "").replace(" ", ""))
    except ValueError:
        return None


class GoogleMaps:
    name = "gmaps"
    kind = "places"

    def fetch(
        self,
        query: str = "",
        limit: int = 60,
        details: bool = False,
        headless: bool = True,
        lang: str = "en",
        scroll_pause: int = 1200,
        **_,
    ) -> Iterator[Place]:
        if not query:
            raise ValueError('maps needs a query, e.g. "dentists in Porto"')

        url = f"https://www.google.com/maps/search/{quote_plus(query)}?hl={lang}"
        with browser_page(headless=headless, locale=f"{lang}-US") as pg:
            pg.goto(url, wait_until="domcontentloaded")
            dismiss_consent(pg)
            try:
                pg.wait_for_selector(SELECTORS["feed"], timeout=15_000)
            except Exception:
                # A query with one obvious answer lands straight on the detail panel.
                place = self._detail(pg)
                if place:
                    yield place
                return

            self._scroll(pg, limit, scroll_pause)
            cards = self._read_cards(pg)

            for card in cards[:limit]:
                if not details:
                    yield card
                    continue
                try:
                    pg.goto(card.url, wait_until="domcontentloaded")
                    pg.wait_for_selector(SELECTORS["detail_title"], timeout=10_000)
                    pg.wait_for_timeout(600)
                    full = self._detail(pg)
                except Exception:
                    full = None
                yield full or card

    # -- internals --------------------------------------------------------
    def _scroll(self, pg, limit: int, pause: int) -> None:
        feed = pg.query_selector(SELECTORS["feed"])
        stale = 0
        seen = 0
        while stale < 3:
            count = len(pg.query_selector_all(SELECTORS["card_link"]))
            if count >= limit:
                return
            stale = stale + 1 if count == seen else 0
            seen = count
            feed.evaluate("el => el.scrollTo(0, el.scrollHeight)")
            pg.wait_for_timeout(pause)

    def _read_cards(self, pg) -> list[Place]:
        raw = pg.evaluate(
            """(sel) => Array.from(document.querySelectorAll(sel.card)).map(card => {
                const link = card.querySelector(sel.card_link);
                if (!link) return null;
                const rating = card.querySelector(sel.card_rating);
                const site = card.querySelector(sel.card_website);
                const info = Array.from(card.querySelectorAll(sel.card_info)).map(e => e.innerText);
                return {
                    name: link.getAttribute('aria-label') || '',
                    url: link.href,
                    rating: rating ? rating.getAttribute('aria-label') : '',
                    website: site ? site.href : '',
                    info: info.join(' | '),
                };
            }).filter(Boolean)""",
            SELECTORS,
        )

        places, seen = [], set()
        for item in raw:
            if item["url"] in seen:
                continue
            seen.add(item["url"])
            rating = reviews = None
            if match := RATING_RE.search(item["rating"] or ""):
                rating = _num(match.group(1))
                reviews = int(_num(match.group(2)) or 0) or None

            info = clean(item["info"]).replace("|", "·")
            parts = [p.strip() for p in info.split("·") if p.strip()]
            phone = ""
            if match := PHONE_RE.search(info):
                digits = re.sub(r"\D", "", match.group(1))
                if 8 <= len(digits) <= 15:
                    phone = clean(match.group(1))
            category = parts[0] if parts else ""
            address = next((p for p in parts[1:] if not PHONE_RE.fullmatch(p)), "")

            coords = COORD_RE.search(item["url"] or "")
            places.append(
                Place(
                    source=self.name,
                    name=clean(item["name"]),
                    category=category,
                    address=address,
                    phone=phone,
                    website=item["website"],
                    rating=rating,
                    reviews=reviews,
                    lat=float(coords.group(1)) if coords else None,
                    lng=float(coords.group(2)) if coords else None,
                    url=item["url"],
                )
            )
        return places

    def _detail(self, pg) -> Place | None:
        def attr(sel: str, name: str = "aria-label") -> str:
            el = pg.query_selector(SELECTORS[sel])
            return clean(el.get_attribute(name) or "") if el else ""

        def text(sel: str) -> str:
            el = pg.query_selector(SELECTORS[sel])
            return clean(el.inner_text()) if el else ""

        title = text("detail_title")
        if not title:
            return None
        coords = COORD_RE.search(pg.url)
        rating = reviews = None
        el = pg.query_selector(SELECTORS["card_rating"])
        if el and (match := RATING_RE.search(el.get_attribute("aria-label") or "")):
            rating = _num(match.group(1))
            reviews = int(_num(match.group(2)) or 0) or None
        return Place(
            source=self.name,
            name=title,
            category=text("detail_category"),
            address=attr("detail_address").removeprefix("Address:").strip(),
            phone=attr("detail_phone").removeprefix("Phone:").strip(),
            website=attr("detail_website", "href"),
            rating=rating,
            reviews=reviews,
            lat=float(coords.group(1)) if coords else None,
            lng=float(coords.group(2)) if coords else None,
            hours=attr("detail_hours"),
            url=pg.url,
        )


REGISTRY = {GoogleMaps.name: GoogleMaps}


def get(name: str = "gmaps"):
    try:
        return REGISTRY[name]()
    except KeyError:
        raise SystemExit(f"unknown maps source {name!r}. available: {', '.join(REGISTRY)}")
