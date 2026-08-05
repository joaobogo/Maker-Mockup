"""LinkedIn as the intent surface.

There is no LinkedIn API to call, so this module ingests what a Sales Navigator
operator can actually produce:

* **lead-list exports** (CSV) — the buying committee, their titles, and the
  connection degree that decides how you reach them;
* **an activity log** (CSV or JSON) — posts, comments, profile views and role
  changes, each with the URL and date it was observed.

Classification is keyword-based and always carries the quote it fired on. That
is deliberate: the brief forbids unsupported conclusions, so a post becomes a
signal only with the text and link attached, and anything ambiguous is left
unclassified rather than guessed at.

LinkedIn is authoritative for what a person said and who they are. It is not
authoritative for whether a job is open — that stays with Apollo.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import date
from io import StringIO
from pathlib import Path
from typing import Any, Iterable

from taasflow_intent.models import (
    ClaimKind,
    Evidence,
    LinkedInPresence,
    Person,
    Signal,
    SourceKind,
)


# --------------------------------------------------------------------------
# Post classification
# --------------------------------------------------------------------------

#: (signal key, phrases).  Order matters: the most specific claim wins.
POST_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "buyer_shared_urgent_roles",
        ("we're hiring", "we are hiring", "urgently hiring", "immediate need",
         "apply now", "open roles", "join our team", "now hiring"),
    ),
    (
        "buyer_posted_hiring_pain",
        ("hard to fill", "struggling to hire", "hiring is hard", "can't find",
         "cannot find", "talent shortage", "no candidates", "hiring challenge",
         "roles open for months", "still looking for"),
    ),
    (
        "buyer_discussed_recruiting_cost",
        ("agency fees", "placement fee", "cost per hire", "time to hire",
         "recruiting costs", "candidate quality", "recruitment spend"),
    ),
    (
        "buyer_building_recruiting_function",
        ("building the recruiting", "building our talent", "scaling the recruiting",
         "first recruiter", "growing the ta team", "building out talent acquisition"),
    ),
    (
        "buyer_growth_objective",
        ("double the team", "grow the team", "headcount plan", "scaling to",
         "expanding the team", "growth plans"),
    ),
    (
        "buyer_engaged_recruiting_content",
        ("rpo", "talent acquisition", "recruiting strategy", "sourcing",
         "employer brand"),
    ),
)

#: Activity types that map straight to a signal without reading the text.
ACTIVITY_TYPE_SIGNALS: dict[str, str] = {
    "profile_view": "buyer_viewed_our_profile",
    "comment": "buyer_commented_on_hiring_content",
    "role_change": "buyer_new_in_role",
    "company_hiring_post": "company_page_hiring_post",
    "company_expansion_post": "company_page_expansion_post",
    "competitor_engagement": "buyer_engaged_competitor",
}


def classify_post(text: str) -> str | None:
    """Map post text to a signal key, or ``None`` when nothing clearly matches.

    Returning ``None`` is a valid, common answer. A post that cannot be
    classified is recorded as unclassified rather than forced into a bucket.
    """
    lowered = " ".join(text.lower().split())
    for key, phrases in POST_RULES:
        if any(phrase in lowered for phrase in phrases):
            return key
    return None


# --------------------------------------------------------------------------
# Sales Navigator lead lists
# --------------------------------------------------------------------------

#: Sales Navigator export headers vary by locale and version, so map loosely.
_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "name": ("name", "full name", "full_name", "lead"),
    "first_name": ("first name", "first_name", "firstname"),
    "last_name": ("last name", "last_name", "lastname"),
    "title": ("title", "job title", "position", "current title"),
    "linkedin_url": ("linkedin url", "profile url", "linkedin_url", "profile link", "url"),
    "company": ("company", "account", "company name", "current company"),
    "domain": ("website", "domain", "company domain", "company website"),
    "connection_degree": ("connection", "degree", "connection degree", "network degree"),
    "mutual_connections": ("shared connections", "mutual connections", "connections in common"),
    "location": ("location", "geography", "region"),
    "headline": ("headline", "summary"),
    "last_activity": ("last activity", "recent activity", "last posted"),
    "open_profile": ("open profile", "openlink", "open link"),
}


def _normalise_header(header: str) -> str:
    key = " ".join(header.strip().lower().replace("_", " ").split())
    for field_name, aliases in _COLUMN_ALIASES.items():
        if key in aliases:
            return field_name
    return key


def _degree(raw: str) -> int | None:
    text = (raw or "").strip().lower()
    for degree, markers in ((1, ("1st", "1")), (2, ("2nd", "2")), (3, ("3rd", "3", "3rd+"))):
        if text in markers or text.startswith(markers[0]):
            return degree
    return None


def _int(raw: Any, default: int = 0) -> int:
    try:
        return int(str(raw).strip().replace("+", "") or default)
    except (TypeError, ValueError):
        return default


def _date(raw: Any) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw).strip()[:10])
    except ValueError:
        return None


def _truthy(raw: Any) -> bool:
    return str(raw).strip().lower() in {"yes", "true", "1", "y", "open"}


def parse_lead_list(
    text: str, *, observed_on: date, default_domain: str = ""
) -> list[Person]:
    """Parse a Sales Navigator lead-list CSV into people.

    ``employment_verified_at`` is deliberately **not** set here. A list export
    says what LinkedIn showed when it was generated; the engine requires
    identity confirmed against Apollo before delivery, so verification is left
    for :func:`taasflow_intent.sources.merge_people` to fill from Apollo.
    """
    reader = csv.DictReader(StringIO(text))
    reader.fieldnames = [_normalise_header(h) for h in (reader.fieldnames or [])]
    people: list[Person] = []

    for row in reader:
        row = {k: (v or "").strip() for k, v in row.items() if k}
        name = row.get("name") or " ".join(
            p for p in (row.get("first_name"), row.get("last_name")) if p
        )
        linkedin_url = row.get("linkedin_url", "")
        if not name or not linkedin_url:
            continue

        presence = LinkedInPresence(
            connection_degree=_degree(row.get("connection_degree", "")),
            mutual_connections=_int(row.get("mutual_connections")),
            open_profile=_truthy(row.get("open_profile")),
            last_activity_at=_date(row.get("last_activity")),
            headline=row.get("headline", ""),
        )
        people.append(
            Person(
                name=name,
                linkedin_url=linkedin_url,
                title=row.get("title", ""),
                company_domain=row.get("domain") or default_domain,
                linkedin=presence,
                activity_score=presence.reachability(observed_on),
                evidence=(
                    Evidence(
                        source=SourceKind.SALES_NAVIGATOR,
                        url=linkedin_url,
                        observed_at=observed_on,
                        snippet=f"{row.get('title', '')} at {row.get('company', '')}".strip(),
                        claim=ClaimKind.IDENTITY,
                    ),
                ),
            )
        )
    return people


# --------------------------------------------------------------------------
# Activity log
# --------------------------------------------------------------------------


@dataclass
class ActivityRecord:
    """One observed LinkedIn action.

    ``url`` and ``observed_on`` are required — an activity without them cannot
    become evidence and is dropped with a note.
    """

    domain: str
    url: str = ""
    observed_on: date | None = None
    person_linkedin_url: str = ""
    activity_type: str = "post"  # post | comment | profile_view | role_change | ...
    text: str = ""
    event_key: str | None = None


@dataclass
class ActivityIngest:
    signals: list[Signal] = field(default_factory=list)
    #: domain -> signals, so the caller can attach them to the right account.
    by_domain: dict[str, list[Signal]] = field(default_factory=dict)
    unclassified: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)


def ingest_activity(records: Iterable[ActivityRecord]) -> ActivityIngest:
    """Turn observed LinkedIn activity into signals, quotes attached."""
    out = ActivityIngest()
    for record in records:
        if not record.url or record.observed_on is None:
            out.dropped.append(
                f"{record.domain or 'unknown'}: activity without a URL or date"
            )
            continue

        key = ACTIVITY_TYPE_SIGNALS.get(record.activity_type)
        if key is None:
            key = classify_post(record.text)
        if key is None:
            out.unclassified.append(
                f"{record.domain}: {record.text[:80]!r} — no clear signal, not scored"
            )
            continue

        is_company_signal = key.startswith("company_page")
        signal = Signal(
            key=key,
            observed_at=record.observed_on,
            event_key=record.event_key,
            person_linkedin_url=record.person_linkedin_url or None,
            note=record.text[:200],
            evidence=(
                Evidence(
                    source=SourceKind.LINKEDIN,
                    url=record.url,
                    observed_at=record.observed_on,
                    snippet=record.text[:280],
                    claim=(
                        ClaimKind.COMPANY_EVENT
                        if is_company_signal
                        else ClaimKind.PERSON_ACTIVITY
                    ),
                    event_key=record.event_key,
                ),
            ),
        )
        out.signals.append(signal)
        out.by_domain.setdefault(record.domain, []).append(signal)
    return out


def parse_activity_file(path: str | Path) -> list[ActivityRecord]:
    """Read an activity log from JSON or CSV."""
    p = Path(path)
    text = p.read_text()
    if p.suffix.lower() == ".json":
        raw_rows = json.loads(text)
        if isinstance(raw_rows, dict):
            raw_rows = raw_rows.get("activity", [])
    else:
        raw_rows = list(csv.DictReader(StringIO(text)))

    records: list[ActivityRecord] = []
    for raw in raw_rows:
        records.append(
            ActivityRecord(
                domain=(raw.get("domain") or "").strip().lower(),
                url=(raw.get("url") or "").strip(),
                observed_on=_date(raw.get("observed_on") or raw.get("date")),
                person_linkedin_url=(raw.get("person_linkedin_url") or "").strip(),
                activity_type=(raw.get("activity_type") or "post").strip(),
                text=raw.get("text") or "",
                event_key=raw.get("event_key") or None,
            )
        )
    return records


def presence_signals(person: Person, *, as_of: date) -> list[Signal]:
    """Reachability facts that belong in the record as signals."""
    signals: list[Signal] = []
    presence = person.linkedin
    if not person.linkedin_url:
        return signals

    if presence.mutual_connections:
        signals.append(
            Signal(
                key="mutual_connections",
                observed_at=as_of,
                person_linkedin_url=person.linkedin_url,
                note=f"{presence.mutual_connections} shared connections",
                evidence=(
                    Evidence(
                        source=SourceKind.SALES_NAVIGATOR,
                        url=person.linkedin_url,
                        observed_at=as_of,
                        snippet=f"{presence.mutual_connections} shared connections",
                        claim=ClaimKind.PERSON_ACTIVITY,
                    ),
                ),
            )
        )
    days = presence.days_since_activity(as_of)
    if days is not None and days <= 30:
        signals.append(
            Signal(
                key="buyer_active_on_linkedin",
                observed_at=presence.last_activity_at or as_of,
                person_linkedin_url=person.linkedin_url,
                note=f"active {days} days ago",
                evidence=(
                    Evidence(
                        source=SourceKind.LINKEDIN,
                        url=person.linkedin_url,
                        observed_at=presence.last_activity_at or as_of,
                        snippet=f"last active {days} days ago",
                        claim=ClaimKind.PERSON_ACTIVITY,
                    ),
                ),
            )
        )
    return signals
