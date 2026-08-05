"""Generic website scraping.

Two modes:

* `extract` — you give CSS selectors, it gives you one row per URL.
* `contacts` — crawl a site's obvious pages (contact/about/imprint) and pull out
  emails, phone numbers and social links. This is the "I have 200 company sites
  from Maps, now get me their emails" step.
"""

from __future__ import annotations

import json
import re
from collections import deque
from typing import Iterable, Iterator
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..http import Blocked, Http
from ..models import Page
from .base import clean, truncate

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"\+?\d[\d\s().\-]{7,}\d")
SOCIAL_HOSTS = ("linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com")
CONTACT_HINTS = ("contact", "about", "impressum", "kontakt", "team", "legal", "support", "contacto", "sobre")
JUNK_EMAIL_SUFFIX = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")


def parse_selectors(pairs: Iterable[str]) -> dict[str, str]:
    """`--select price=.product .price` -> {"price": ".product .price"}"""
    out: dict[str, str] = {}
    for pair in pairs:
        name, sep, sel = pair.partition("=")
        if not sep:
            raise SystemExit(f"bad --select {pair!r}; expected name=css-selector")
        out[name.strip()] = sel.strip()
    return out


def apply_selector(soup: BeautifulSoup, selector: str) -> str:
    """Supports `sel`, `sel::attr(href)` and `sel::list` (join all matches)."""
    want_list = selector.endswith("::list")
    selector = selector.removesuffix("::list")
    attr = None
    if match := re.search(r"::attr\(([^)]+)\)$", selector):
        attr, selector = match.group(1), selector[: match.start()]

    nodes = soup.select(selector.strip())
    if not nodes:
        return ""
    values = [
        clean(n.get(attr, "")) if attr else clean(n.get_text(" "))
        for n in (nodes if want_list else nodes[:1])
    ]
    return " | ".join(v for v in values if v)


def _fetch_html(url: str, http: Http, render: bool, headless: bool = True) -> str:
    if not render:
        return http.get(url).text
    from ..browser import page as browser_page

    with browser_page(headless=headless) as pg:
        pg.goto(url, wait_until="networkidle")
        return pg.content()


class SiteExtract:
    name = "site"
    kind = "pages"

    def fetch(
        self,
        urls: list[str],
        selectors: dict[str, str] | None = None,
        render: bool = False,
        keep_text: bool = False,
        http: Http | None = None,
        **_,
    ) -> Iterator[Page]:
        http = http or Http()
        selectors = selectors or {}
        for url in urls:
            try:
                html = _fetch_html(url, http, render)
            except (Blocked, RuntimeError) as exc:
                yield Page(source=self.name, url=url, title="", data=json.dumps({"error": str(exc)}))
                continue
            soup = BeautifulSoup(html, "lxml")
            data = {name: apply_selector(soup, sel) for name, sel in selectors.items()}
            yield Page(
                source=self.name,
                url=url,
                title=clean(soup.title.get_text()) if soup.title else "",
                data=json.dumps(data, ensure_ascii=False),
                text=truncate(soup.get_text(" "), 8000) if keep_text else "",
            )


class Contacts:
    name = "contacts"
    kind = "pages"

    def fetch(
        self,
        urls: list[str],
        max_pages: int = 8,
        render: bool = False,
        http: Http | None = None,
        **_,
    ) -> Iterator[Page]:
        http = http or Http()
        for start in urls:
            yield self._crawl(start, http, max_pages, render)

    def _crawl(self, start: str, http: Http, max_pages: int, render: bool) -> Page:
        if not start.startswith("http"):
            start = "https://" + start
        host = urlparse(start).netloc
        queue: deque[str] = deque([start])
        seen: set[str] = set()
        emails: set[str] = set()
        phones: set[str] = set()
        socials: set[str] = set()
        title = ""
        errors: list[str] = []

        while queue and len(seen) < max_pages:
            url = queue.popleft()
            if url in seen:
                continue
            seen.add(url)
            try:
                html = _fetch_html(url, http, render)
            except (Blocked, RuntimeError) as exc:
                errors.append(f"{url}: {exc}")
                continue
            soup = BeautifulSoup(html, "lxml")
            if not title and soup.title:
                title = clean(soup.title.get_text())

            text = soup.get_text(" ")
            emails |= {
                e.lower() for e in EMAIL_RE.findall(text) if not e.lower().endswith(JUNK_EMAIL_SUFFIX)
            }

            links: list[str] = []
            for a in soup.select("a[href]"):
                href = a["href"].strip()
                if href.startswith("mailto:"):
                    addr = href[7:].split("?")[0].strip().lower()
                    if EMAIL_RE.fullmatch(addr):
                        emails.add(addr)
                    continue
                if href.startswith("tel:"):
                    phones.add(clean(href[4:]))
                    continue
                absolute = urljoin(url, href)
                if any(h in absolute for h in SOCIAL_HOSTS):
                    socials.add(absolute.split("?")[0])
                elif urlparse(absolute).netloc == host and absolute.startswith("http"):
                    links.append(absolute.split("#")[0])

            for candidate in PHONE_RE.findall(text):
                digits = re.sub(r"\D", "", candidate)
                if 9 <= len(digits) <= 15:
                    phones.add(clean(candidate))

            # Queue the pages most likely to hold contact details first.
            promising = [l for l in links if any(h in l.lower() for h in CONTACT_HINTS)]
            for link in promising + links:
                if link not in seen and len(queue) < max_pages * 3:
                    queue.append(link)

        return Page(
            source=self.name,
            url=start,
            title=title,
            emails=", ".join(sorted(emails)[:20]),
            phones=", ".join(sorted(phones)[:10]),
            socials=", ".join(sorted(socials)[:10]),
            data=json.dumps(
                {"pages_crawled": len(seen), "errors": errors[:5]}, ensure_ascii=False
            ),
        )


REGISTRY = {SiteExtract.name: SiteExtract, Contacts.name: Contacts}


def get(name: str):
    try:
        return REGISTRY[name]()
    except KeyError:
        raise SystemExit(f"unknown website source {name!r}. available: {', '.join(REGISTRY)}")
