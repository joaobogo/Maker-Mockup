"""Polite HTTP client: per-host throttling, retries, optional robots.txt check."""

from __future__ import annotations

import random
import time
import urllib.robotparser as robotparser
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


class Blocked(RuntimeError):
    """robots.txt disallows this URL."""


class Http:
    def __init__(
        self,
        *,
        delay: float = 1.0,
        jitter: float = 0.4,
        timeout: float = 20.0,
        retries: int = 3,
        obey_robots: bool = True,
        user_agent: str = UA,
        headers: dict | None = None,
    ):
        self.delay = delay
        self.jitter = jitter
        self.retries = retries
        self.obey_robots = obey_robots
        self.user_agent = user_agent
        self._last: dict[str, float] = {}
        self._robots: dict[str, robotparser.RobotFileParser | None] = {}
        self.client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "User-Agent": user_agent,
                "Accept-Language": "en-US,en;q=0.9",
                **(headers or {}),
            },
        )

    # -- politeness -------------------------------------------------------
    def _throttle(self, url: str) -> None:
        host = urlparse(url).netloc
        wait = self.delay + random.uniform(0, self.jitter)
        elapsed = time.monotonic() - self._last.get(host, 0.0)
        if elapsed < wait:
            time.sleep(wait - elapsed)
        self._last[host] = time.monotonic()

    def allowed(self, url: str) -> bool:
        if not self.obey_robots:
            return True
        parts = urlparse(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp = robotparser.RobotFileParser()
            try:
                resp = self.client.get(urljoin(base, "/robots.txt"), timeout=10)
                if resp.status_code < 400:
                    rp.parse(resp.text.splitlines())
                else:
                    rp = None  # no robots.txt -> allowed
            except httpx.HTTPError:
                rp = None
            self._robots[base] = rp
        rp = self._robots[base]
        return True if rp is None else rp.can_fetch(self.user_agent, url)

    # -- requests ---------------------------------------------------------
    def get(self, url: str, **kw) -> httpx.Response:
        if not self.allowed(url):
            raise Blocked(f"robots.txt disallows {url} (use --no-robots to override)")
        last_err: Exception | None = None
        for attempt in range(self.retries):
            self._throttle(url)
            try:
                resp = self.client.get(url, **kw)
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(
                        f"HTTP {resp.status_code}", request=resp.request, response=resp
                    )
                resp.raise_for_status()
                return resp
            except httpx.HTTPError as exc:
                last_err = exc
                time.sleep(2**attempt + random.uniform(0, 0.5))
        raise RuntimeError(f"GET {url} failed after {self.retries} tries: {last_err}")

    def json(self, url: str, **kw):
        return self.get(url, **kw).json()

    def soup(self, url: str, **kw) -> BeautifulSoup:
        return BeautifulSoup(self.get(url, **kw).text, "lxml")

    def close(self) -> None:
        self.client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
