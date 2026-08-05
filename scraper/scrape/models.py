"""Record types. One dataclass per table; `key()` is what dedupe hangs off."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, asdict
from typing import Any


def _hash(*parts: Any) -> str:
    raw = "|".join("" if p is None else str(p) for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class Job:
    source: str
    title: str
    company: str = ""
    location: str = ""
    remote: int = 0
    salary: str = ""
    url: str = ""
    posted_at: str = ""
    tags: str = ""
    description: str = ""
    external_id: str = ""

    def key(self) -> str:
        return _hash(self.source, self.external_id or self.url or (self.title + self.company))

    def as_row(self) -> dict:
        return asdict(self)


@dataclass
class Place:
    source: str
    name: str
    category: str = ""
    address: str = ""
    phone: str = ""
    website: str = ""
    rating: float | None = None
    reviews: int | None = None
    lat: float | None = None
    lng: float | None = None
    hours: str = ""
    url: str = ""

    def key(self) -> str:
        return _hash(self.source, self.url or (self.name + self.address))

    def as_row(self) -> dict:
        return asdict(self)


@dataclass
class Page:
    source: str
    url: str
    title: str = ""
    emails: str = ""
    phones: str = ""
    socials: str = ""
    data: str = ""  # JSON blob of custom selector output
    text: str = ""

    def key(self) -> str:
        return _hash(self.source, self.url)

    def as_row(self) -> dict:
        return asdict(self)


KIND_FOR_TYPE = {Job: "jobs", Place: "places", Page: "pages"}


def kind_of(record) -> str:
    return KIND_FOR_TYPE[type(record)]
