"""Canonical representation of a unit of work, whichever side it came from."""

from __future__ import annotations

import datetime as _dt
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

RAID_REF_RE = re.compile(r"\b([A-Z]{1,5}-\d{1,4})\b")
ACTION_ID_RE = re.compile(r"^A-\d+$")


def to_date(value: Any) -> _dt.date | None:
    """Coerce whatever a workbook cell or an API field holds into a date."""
    if value is None or value == "":
        return None
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value
    text = str(value).strip()
    if not text:
        return None
    # ISO first (covers 2026-08-06 and 2026-08-06T17:14:36.316Z)
    iso = text.replace("Z", "+00:00")
    try:
        return _dt.datetime.fromisoformat(iso).date()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%b-%Y", "%Y/%m/%d"):
        try:
            return _dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def to_datetime(value: Any) -> _dt.datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, _dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=_dt.timezone.utc)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = _dt.datetime.fromisoformat(text)
    except ValueError:
        d = to_date(text)
        if d is None:
            return None
        parsed = _dt.datetime.combine(d, _dt.time.min)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=_dt.timezone.utc)


def iso_date(value: _dt.date | None) -> str | None:
    return value.isoformat() if value else None


def normalize_text(value: Any) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace.

    Used for similarity scoring and for equality checks that should not fire on
    a stray em-dash or a double space.
    """
    if value is None:
        return ""
    text = unicodedata.normalize("NFKD", str(value))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_client(value: Any) -> str:
    """Client headers are compared case- and separator-insensitively."""
    if value is None:
        return ""
    text = str(value).replace("·", "/").replace("|", "/")
    parts = [normalize_text(p) for p in text.split("/")]
    return " / ".join(p for p in parts if p)


def client_segments(value: Any) -> list[str]:
    """['market movers / cogent law', 'cogent law', 'market movers'] — most specific first."""
    full = normalize_client(value)
    if not full:
        return []
    parts = [p.strip() for p in full.split("/") if p.strip()]
    out = [full]
    if len(parts) > 1:
        out.append(parts[-1])
        out.append(parts[0])
    return list(dict.fromkeys(out))


def extract_raid_refs(text: Any) -> list[str]:
    if not text:
        return []
    refs = [m for m in RAID_REF_RE.findall(str(text)) if not ACTION_ID_RE.match(m)]
    return list(dict.fromkeys(refs))


@dataclass
class Item:
    """One unit of work, normalized. `source` is 'raid' or 'attio'."""

    source: str
    key: str
    client: str = ""
    title: str = ""
    description: str = ""
    owner: str = ""
    due: _dt.date | None = None
    done: bool = False
    attio_id: str | None = None
    raid_ref: str | None = None
    raid_refs: list[str] = field(default_factory=list)
    action_id: str | None = None
    row: int | None = None
    added_by: str = ""
    modified_at: _dt.datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def ref(self) -> str:
        """Human-facing identifier used in the sync log and the digest."""
        if self.source == "raid":
            return self.raid_ref or self.key
        return self.action_id or self.raid_ref or self.key

    def status_label(self, cfg_status: dict) -> str:
        return cfg_status["done_default"] if self.done else cfg_status["open_default"]

    def to_json(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "key": self.key,
            "client": self.client,
            "title": self.title,
            "description": self.description,
            "owner": self.owner,
            "due": iso_date(self.due),
            "done": self.done,
            "attio_id": self.attio_id,
            "raid_ref": self.raid_ref,
            "raid_refs": self.raid_refs,
            "action_id": self.action_id,
            "row": self.row,
            "added_by": self.added_by,
            "modified_at": self.modified_at.isoformat() if self.modified_at else None,
        }


def is_done(status_value: Any, cfg_status: dict) -> bool:
    return normalize_text(status_value) in {
        normalize_text(v) for v in cfg_status["done_values"]
    }
