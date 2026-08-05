"""Job-posting snapshots: verifying openings without a careers-page crawler.

The original rule was "an opening is active only when its company application
page still works". With Apollo as the only hiring source there is no crawler to
fetch that page, so the rule is re-expressed in terms of what Apollo actually
gives us — the set of postings live *right now* — plus the one thing a single
API response cannot provide: history.

Each pull is stored. Diffing consecutive pulls yields exactly what the brief
wanted the crawl for:

* **active** — present in the latest pull, and seen in at least two pulls, so
  it is not a one-off feed artefact;
* **closed** — present before, absent now. A posting that drops out of the feed
  is filled or pulled, and stops counting immediately;
* **true first_seen / last_seen** — from our own observation history, not from
  a provider field that may reset when a posting is edited;
* **a real 30/60-day baseline** — what was open then, counted then, rather than
  inferred from a posting's current age.

The first pull for an account therefore cannot confirm anything. That is
correct and worth saying out loud: a brand-new account is *unverified*, not
*empty*, and the engine reports it that way rather than scoring it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable

from taasflow_intent.models import ApplyStatus, JobOpening, SourceKind, Verification


#: Pulls a posting must appear in before it counts as confirmed active.
CONFIRMING_PULLS = 2


@dataclass
class PostingRecord:
    """Everything we have observed about one posting across pulls."""

    key: str
    title: str
    url: str
    first_seen: date
    last_seen: date
    #: Dates of every pull this posting appeared in, oldest first.
    seen_on: list[date] = field(default_factory=list)
    location: str = ""
    country: str = ""
    department: str = ""
    requisition_id: str | None = None
    skill_family: str = ""
    #: Incremented when a posting disappears and later returns.
    repost_count: int = 0
    closed_on: date | None = None

    @property
    def pulls(self) -> int:
        return len(self.seen_on)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "url": self.url,
            "first_seen": self.first_seen.isoformat(),
            "last_seen": self.last_seen.isoformat(),
            "seen_on": [d.isoformat() for d in self.seen_on],
            "location": self.location,
            "country": self.country,
            "department": self.department,
            "requisition_id": self.requisition_id,
            "skill_family": self.skill_family,
            "repost_count": self.repost_count,
            "closed_on": self.closed_on.isoformat() if self.closed_on else None,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PostingRecord":
        return cls(
            key=raw["key"],
            title=raw["title"],
            url=raw.get("url", ""),
            first_seen=date.fromisoformat(raw["first_seen"]),
            last_seen=date.fromisoformat(raw["last_seen"]),
            seen_on=[date.fromisoformat(d) for d in raw.get("seen_on", [])],
            location=raw.get("location", ""),
            country=raw.get("country", ""),
            department=raw.get("department", ""),
            requisition_id=raw.get("requisition_id"),
            skill_family=raw.get("skill_family", ""),
            repost_count=raw.get("repost_count", 0),
            closed_on=(
                date.fromisoformat(raw["closed_on"]) if raw.get("closed_on") else None
            ),
        )

    @property
    def observed_from(self) -> date:
        """The first time *we* saw it, ignoring the provider's posted_at.

        ``first_seen`` may predate our history — Apollo reports when a role was
        posted, which can be months before we started watching. That is the
        right basis for ageing and the wrong basis for "was this open when we
        looked", which is a question about our own observations.
        """
        return min(self.seen_on) if self.seen_on else self.first_seen

    def was_open_on(self, when: date) -> bool:
        """True when we observed this posting live on ``when``."""
        if self.observed_from > when:
            return False
        if self.closed_on is not None and self.closed_on <= when:
            return False
        return True


def posting_key(
    title: str, location: str, requisition_id: str | None = None
) -> str:
    if requisition_id:
        return f"req:{requisition_id.strip().lower()}"
    return f"title:{' '.join(title.lower().split())}|{' '.join(location.lower().split())}"


@dataclass
class AccountSnapshots:
    """Observation history for one company's postings."""

    domain: str
    postings: dict[str, PostingRecord] = field(default_factory=dict)
    pull_dates: list[date] = field(default_factory=list)

    @property
    def pulls(self) -> int:
        return len(self.pull_dates)

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain": self.domain,
            "pull_dates": [d.isoformat() for d in self.pull_dates],
            "postings": {k: p.to_dict() for k, p in self.postings.items()},
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AccountSnapshots":
        return cls(
            domain=raw["domain"],
            pull_dates=[date.fromisoformat(d) for d in raw.get("pull_dates", [])],
            postings={
                k: PostingRecord.from_dict(v)
                for k, v in (raw.get("postings") or {}).items()
            },
        )

    # -- recording ---------------------------------------------------------

    def record_pull(self, postings: Iterable[JobOpening], *, on: date) -> "PullDiff":
        """Fold one pull into the history and report what changed."""
        if on in self.pull_dates:
            # Re-running the same day must not double-count as a second pull.
            self.pull_dates = [d for d in self.pull_dates if d != on]
        self.pull_dates.append(on)
        self.pull_dates.sort()

        diff = PullDiff(on=on)
        seen_keys: set[str] = set()

        for job in postings:
            key = posting_key(job.title, job.location, job.requisition_id)
            seen_keys.add(key)
            record = self.postings.get(key)
            if record is None:
                self.postings[key] = PostingRecord(
                    key=key,
                    title=job.title,
                    url=job.url,
                    first_seen=min(job.first_seen, on),
                    last_seen=on,
                    seen_on=[on],
                    location=job.location,
                    country=job.country,
                    department=job.department,
                    requisition_id=job.requisition_id,
                    skill_family=job.skill_family,
                )
                diff.opened.append(key)
                continue

            if record.closed_on is not None:
                # It came back: that is a repost, and reposts are a signal.
                record.repost_count += 1
                record.closed_on = None
                diff.reopened.append(key)
            record.last_seen = on
            if on not in record.seen_on:
                record.seen_on.append(on)
            record.url = job.url or record.url
            diff.still_open.append(key)

        for key, record in self.postings.items():
            if key in seen_keys or record.closed_on is not None:
                continue
            record.closed_on = on
            diff.closed.append(key)

        return diff

    # -- reading -----------------------------------------------------------

    def active_openings(self, *, as_of: date) -> list[JobOpening]:
        """Confirmed-active postings, as :class:`JobOpening` for the engine."""
        out: list[JobOpening] = []
        for record in self.postings.values():
            if record.closed_on is not None:
                continue
            confirmed = record.pulls >= CONFIRMING_PULLS
            out.append(
                JobOpening(
                    title=record.title,
                    source=SourceKind.APOLLO_JOBS,
                    url=record.url,
                    first_seen=record.first_seen,
                    last_seen=record.last_seen,
                    location=record.location,
                    country=record.country,
                    department=record.department,
                    requisition_id=record.requisition_id,
                    apply_status=(
                        ApplyStatus.OK if confirmed else ApplyStatus.UNCHECKED
                    ),
                    repost_count=record.repost_count,
                    skill_family=record.skill_family,
                    verification=(
                        Verification.SNAPSHOT
                        if confirmed
                        else Verification.SINGLE_SIGHTING
                    ),
                    seen_in_pulls=record.pulls,
                )
            )
        return out

    def open_count_on(self, when: date) -> int:
        """How many postings were live on a past date, by our own records."""
        return sum(1 for r in self.postings.values() if r.was_open_on(when))

    def closed_since(self, when: date) -> int:
        return sum(
            1
            for r in self.postings.values()
            if r.closed_on is not None and r.closed_on >= when
        )

    def coverage_note(self, *, as_of: date) -> str | None:
        """What the history cannot yet support, stated plainly."""
        if self.pulls == 0:
            return "no job-posting history for this account"
        if self.pulls < CONFIRMING_PULLS:
            return (
                "first pull for this account — postings are sighted but not yet "
                "confirmed by a second pull"
            )
        span = (as_of - self.pull_dates[0]).days
        if span < 30:
            return (
                f"only {span} days of job history — hiring change is measured "
                "against a partial baseline"
            )
        return None


@dataclass
class PullDiff:
    on: date
    opened: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    reopened: list[str] = field(default_factory=list)
    still_open: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"{len(self.opened)} new, {len(self.still_open)} still open, "
            f"{len(self.closed)} closed, {len(self.reopened)} reposted"
        )


@dataclass
class SnapshotStore:
    """Job-posting history for every monitored account."""

    path: Path | None = None
    accounts: dict[str, AccountSnapshots] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> "SnapshotStore":
        p = Path(path)
        store = cls(path=p)
        if p.exists():
            raw = json.loads(p.read_text())
            store.accounts = {
                domain: AccountSnapshots.from_dict(data)
                for domain, data in raw.items()
            }
        return store

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {d: a.to_dict() for d, a in self.accounts.items()},
                indent=2,
                sort_keys=True,
            )
        )

    def for_account(self, domain: str) -> AccountSnapshots:
        return self.accounts.setdefault(domain, AccountSnapshots(domain=domain))

    def record_pull(
        self, domain: str, postings: Iterable[JobOpening], *, on: date
    ) -> PullDiff:
        return self.for_account(domain).record_pull(postings, on=on)

    def baseline(self, domain: str, *, as_of: date, days: int = 30) -> int | None:
        """Openings live ``days`` ago, or ``None`` if history does not reach."""
        account = self.accounts.get(domain)
        if account is None or not account.pull_dates:
            return None
        when = as_of - timedelta(days=days)
        if account.pull_dates[0] > when:
            return None  # we were not watching yet; do not guess
        return account.open_count_on(when)
