"""Job board adapters.

Two families:

* **API/feed based** (remoteok, weworkremotely, greenhouse, lever, ashby,
  linkedin-guest) — plain HTTP, stable, no browser. Start here.
* **HTML based** (indeed) — needs Playwright and breaks whenever the site
  reshuffles its markup or decides you look like a bot.
"""

from __future__ import annotations

import json
import re
from typing import Iterator
from urllib.parse import quote_plus, urlencode

from bs4 import BeautifulSoup

from ..http import Http
from ..models import Job
from .base import clean, truncate


def _matches(text: str, query: str) -> bool:
    """Every whitespace-separated term must appear somewhere in the record."""
    if not query:
        return True
    haystack = text.lower()
    return all(term in haystack for term in query.lower().split())


# ---------------------------------------------------------------- remoteok
class RemoteOK:
    name = "remoteok"
    kind = "jobs"
    api = "https://remoteok.com/api"

    def fetch(self, query: str = "", limit: int = 100, http: Http | None = None, **_) -> Iterator[Job]:
        http = http or Http()
        rows = http.json(self.api)
        count = 0
        for row in rows:
            if not isinstance(row, dict) or "position" not in row:
                continue  # first element is RemoteOK's legal notice
            blob = " ".join(
                str(row.get(k, "")) for k in ("position", "company", "tags", "description", "location")
            )
            if not _matches(blob, query):
                continue
            salary = ""
            if row.get("salary_min"):
                salary = f"${row['salary_min']:,}–${row.get('salary_max', 0):,}"
            yield Job(
                source=self.name,
                title=clean(row.get("position")),
                company=clean(row.get("company")),
                location=clean(row.get("location")) or "Remote",
                remote=1,
                salary=salary,
                url=row.get("url") or row.get("apply_url", ""),
                posted_at=(row.get("date") or "")[:10],
                tags=",".join(row.get("tags") or []),
                description=truncate(row.get("description", "")),
                external_id=str(row.get("id", "")),
            )
            count += 1
            if count >= limit:
                return


# -------------------------------------------------------- we work remotely
class WeWorkRemotely:
    name = "weworkremotely"
    kind = "jobs"

    def fetch(self, query: str = "", limit: int = 100, http: Http | None = None, **_) -> Iterator[Job]:
        http = http or Http()
        url = (
            f"https://weworkremotely.com/remote-jobs/search.rss?term={quote_plus(query)}"
            if query
            else "https://weworkremotely.com/remote-jobs.rss"
        )
        soup = BeautifulSoup(http.get(url).text, "xml")
        for i, item in enumerate(soup.find_all("item")):
            if i >= limit:
                return
            raw_title = clean(item.title.text if item.title else "")
            company, _, title = raw_title.partition(":")
            region = item.find("region")
            yield Job(
                source=self.name,
                title=clean(title) or raw_title,
                company=clean(company),
                location=clean(region.text) if region else "Remote",
                remote=1,
                url=clean(item.link.text if item.link else ""),
                posted_at=clean(item.pubDate.text if item.pubDate else "")[:16],
                description=truncate(item.description.text if item.description else ""),
                external_id=clean(item.link.text if item.link else ""),
            )


# ------------------------------------------------- greenhouse / lever / ashby
class Greenhouse:
    """Per-company board. `company` is the slug in boards.greenhouse.io/<slug>."""

    name = "greenhouse"
    kind = "jobs"

    def fetch(
        self, company: str = "", query: str = "", limit: int = 200, http: Http | None = None, **_
    ) -> Iterator[Job]:
        if not company:
            raise ValueError("greenhouse needs --company (the boards.greenhouse.io/<slug> name)")
        http = http or Http()
        data = http.json(f"https://boards-api.greenhouse.io/v1/boards/{company}/jobs?content=true")
        for i, row in enumerate(data.get("jobs", [])):
            if i >= limit:
                return
            body = clean(row.get("content", ""))
            if not _matches(f"{row.get('title','')} {body}", query):
                continue
            yield Job(
                source=self.name,
                title=clean(row.get("title")),
                company=company,
                location=clean((row.get("location") or {}).get("name")),
                url=row.get("absolute_url", ""),
                posted_at=(row.get("updated_at") or "")[:10],
                description=truncate(body),
                external_id=str(row.get("id", "")),
            )


class Lever:
    name = "lever"
    kind = "jobs"

    def fetch(
        self, company: str = "", query: str = "", limit: int = 200, http: Http | None = None, **_
    ) -> Iterator[Job]:
        if not company:
            raise ValueError("lever needs --company (the jobs.lever.co/<slug> name)")
        http = http or Http()
        rows = http.json(f"https://api.lever.co/v0/postings/{company}?mode=json")
        for i, row in enumerate(rows):
            if i >= limit:
                return
            cats = row.get("categories") or {}
            body = row.get("descriptionPlain", "")
            if not _matches(f"{row.get('text','')} {body}", query):
                continue
            yield Job(
                source=self.name,
                title=clean(row.get("text")),
                company=company,
                location=clean(cats.get("location")),
                remote=int("remote" in str(cats.get("location", "")).lower()),
                url=row.get("hostedUrl", ""),
                posted_at=str(row.get("createdAt", ""))[:10],
                tags=",".join(filter(None, [cats.get("team"), cats.get("commitment")])),
                description=truncate(body),
                external_id=row.get("id", ""),
            )


class Ashby:
    name = "ashby"
    kind = "jobs"

    def fetch(
        self, company: str = "", query: str = "", limit: int = 200, http: Http | None = None, **_
    ) -> Iterator[Job]:
        if not company:
            raise ValueError("ashby needs --company (the jobs.ashbyhq.com/<slug> name)")
        http = http or Http()
        data = http.json(f"https://api.ashbyhq.com/posting-api/job-board/{company}")
        for i, row in enumerate(data.get("jobs", [])):
            if i >= limit:
                return
            body = clean(row.get("descriptionPlain") or row.get("descriptionHtml", ""))
            if not _matches(f"{row.get('title','')} {body}", query):
                continue
            yield Job(
                source=self.name,
                title=clean(row.get("title")),
                company=company,
                location=clean(row.get("location")),
                remote=int(bool(row.get("isRemote"))),
                url=row.get("jobUrl", ""),
                posted_at=(row.get("publishedAt") or "")[:10],
                tags=clean(row.get("department")),
                description=truncate(body),
                external_id=row.get("id", ""),
            )


# --------------------------------------------------------------- linkedin
class LinkedIn:
    """LinkedIn's logged-out job widget. Returns HTML card fragments, 10 per page.

    No auth, no browser — but it is rate limited hard. Keep --delay >= 2 and
    expect 429s if you page too deep.
    """

    name = "linkedin"
    kind = "jobs"
    api = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"

    def fetch(
        self,
        query: str = "",
        location: str = "",
        limit: int = 50,
        remote: bool = False,
        since_days: int | None = None,
        http: Http | None = None,
        **_,
    ) -> Iterator[Job]:
        http = http or Http(delay=2.0)
        seen = 0
        for start in range(0, limit + 10, 10):
            params = {"keywords": query, "location": location, "start": start}
            if remote:
                params["f_WT"] = 2
            if since_days:
                params["f_TPR"] = f"r{int(since_days) * 86400}"
            soup = BeautifulSoup(http.get(f"{self.api}?{urlencode(params)}").text, "lxml")
            cards = soup.select("li")
            if not cards:
                return
            for card in cards:
                title = card.select_one(".base-search-card__title")
                company = card.select_one(".base-search-card__subtitle")
                loc = card.select_one(".job-search-card__location")
                link = card.select_one("a.base-card__full-link") or card.select_one("a")
                date = card.select_one("time")
                href = (link.get("href", "").split("?")[0]) if link else ""
                if not title:
                    continue
                yield Job(
                    source=self.name,
                    title=clean(title.get_text()),
                    company=clean(company.get_text()) if company else "",
                    location=clean(loc.get_text()) if loc else location,
                    remote=int(remote),
                    url=href,
                    posted_at=(date.get("datetime", "") if date else ""),
                    external_id=re.sub(r"\D", "", href.rsplit("-", 1)[-1]) if href else "",
                )
                seen += 1
                if seen >= limit:
                    return


# ----------------------------------------------------------------- indeed
class Indeed:
    """Indeed search results via Playwright.

    Indeed fights scrapers (Cloudflare + rotating class names). This works often
    enough for personal use; when it doesn't, run with --headed and solve the
    challenge once, or fall back to the API-based sources above.
    """

    name = "indeed"
    kind = "jobs"

    def fetch(
        self,
        query: str = "",
        location: str = "",
        limit: int = 50,
        domain: str = "www.indeed.com",
        headless: bool = True,
        **_,
    ) -> Iterator[Job]:
        from ..browser import page as browser_page

        with browser_page(headless=headless) as pg:
            seen = 0
            for start in range(0, limit + 15, 15):
                url = f"https://{domain}/jobs?{urlencode({'q': query, 'l': location, 'start': start})}"
                pg.goto(url, wait_until="domcontentloaded")
                pg.wait_for_timeout(2500)
                if "captcha" in pg.url or "challenge" in pg.content()[:2000].lower():
                    raise RuntimeError(
                        "Indeed served a bot challenge. Re-run with --headed and solve it, "
                        "or use a different source."
                    )
                cards = pg.query_selector_all("div.job_seen_beacon, [data-testid='slider_item']")
                if not cards:
                    return
                for card in cards:
                    def txt(sel: str) -> str:
                        el = card.query_selector(sel)
                        return clean(el.inner_text()) if el else ""

                    link = card.query_selector("h2 a, a.jcs-JobTitle")
                    href = link.get_attribute("href") if link else ""
                    if href and href.startswith("/"):
                        href = f"https://{domain}{href}"
                    title = txt("h2 span") or txt("h2")
                    if not title:
                        continue
                    yield Job(
                        source=self.name,
                        title=title,
                        company=txt("[data-testid='company-name'], span.companyName"),
                        location=txt("[data-testid='text-location'], div.companyLocation"),
                        salary=txt("[data-testid='attribute_snippet_testid'], div.salary-snippet-container"),
                        url=href or "",
                        description=txt("[data-testid='belowJobSnippet'], div.job-snippet"),
                        external_id=(card.get_attribute("data-jk") or ""),
                    )
                    seen += 1
                    if seen >= limit:
                        return


class HackerNews:
    """Latest 'Ask HN: Who is hiring?' thread, via the Algolia API."""

    name = "hnhiring"
    kind = "jobs"

    def fetch(self, query: str = "", limit: int = 100, http: Http | None = None, **_) -> Iterator[Job]:
        http = http or Http()
        search = http.json(
            "https://hn.algolia.com/api/v1/search?tags=story,author_whoishiring"
            "&query=who%20is%20hiring&hitsPerPage=1"
        )
        hits = search.get("hits") or []
        if not hits:
            return
        thread = http.json(f"https://hn.algolia.com/api/v1/items/{hits[0]['objectID']}")
        for i, child in enumerate(thread.get("children") or []):
            if i >= limit:
                return
            body = clean(child.get("text") or "")
            if not body or not _matches(body, query):
                continue
            head = body.split("|")
            yield Job(
                source=self.name,
                title=clean(head[1]) if len(head) > 1 else body[:80],
                company=clean(head[0])[:80],
                location=clean(head[2]) if len(head) > 2 else "",
                remote=int("remote" in body.lower()),
                url=f"https://news.ycombinator.com/item?id={child.get('id')}",
                posted_at=(child.get("created_at") or "")[:10],
                description=truncate(body),
                external_id=str(child.get("id")),
            )


REGISTRY = {
    s.name: s
    for s in (RemoteOK, WeWorkRemotely, Greenhouse, Lever, Ashby, LinkedIn, Indeed, HackerNews)
}


def get(name: str):
    try:
        return REGISTRY[name]()
    except KeyError:
        raise SystemExit(f"unknown job source {name!r}. available: {', '.join(REGISTRY)}")


def dump_registry() -> str:
    return json.dumps(sorted(REGISTRY), indent=2)
