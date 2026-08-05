"""Source contract: a name, a kind, and a generator of records."""

from __future__ import annotations

import re
from typing import Iterator, Protocol


class Source(Protocol):
    name: str
    kind: str  # jobs | places | pages

    def fetch(self, **opts) -> Iterator:
        ...


def clean(text: str | None) -> str:
    """Collapse whitespace; strip tags if raw HTML slipped through."""
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def truncate(text: str, limit: int = 4000) -> str:
    text = clean(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"
