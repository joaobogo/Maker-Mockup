"""Playwright helper for the sites that only render under a real browser."""

from __future__ import annotations

import os
from contextlib import contextmanager

from .http import UA

# Chromium normally comes from `playwright install chromium`. Set
# SCRAPE_BROWSER_PATH to point at an existing Chrome/Chromium binary instead
# (useful on managed images, or to reuse a real Chrome profile).
BROWSER_PATH = os.environ.get("SCRAPE_BROWSER_PATH") or None
STEALTH = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
"""


@contextmanager
def page(headless: bool = True, locale: str = "en-US", timeout: int = 30_000, proxy: str | None = None):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - dependency hint
        raise SystemExit(
            "This source needs Playwright:\n"
            "  pip install playwright && playwright install chromium"
        ) from exc

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=headless,
            executable_path=BROWSER_PATH,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            proxy={"server": proxy} if proxy else None,
        )
        ctx = browser.new_context(
            user_agent=UA,
            locale=locale,
            viewport={"width": 1400, "height": 950},
        )
        ctx.set_default_timeout(timeout)
        ctx.add_init_script(STEALTH)
        pg = ctx.new_page()
        try:
            yield pg
        finally:
            ctx.close()
            browser.close()


def dismiss_consent(pg) -> None:
    """Google's cookie wall, in whatever language it decided on."""
    patterns = ["Accept all", "Reject all", "I agree", "Aceitar tudo", "Rejeitar tudo", "Alle akzeptieren"]
    for label in patterns:
        try:
            btn = pg.get_by_role("button", name=label, exact=False)
            if btn.count():
                btn.first.click(timeout=3000)
                pg.wait_for_timeout(1000)
                return
        except Exception:
            continue
