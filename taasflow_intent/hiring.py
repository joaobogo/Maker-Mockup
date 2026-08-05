"""Turning raw job data into verified hiring facts.

The brief's quality rules live here:

* an opening counts as *active* only when its own application page still works;
* duplicate titles, locations and requisition ids are consolidated;
* aggregator-only postings never become evidence of hiring;
* everything the engine could not verify is recorded rather than dropped.

Acceleration and ageing are derived from ``first_seen`` / ``last_seen``, which
is what PredictLeads-style providers and careers-page crawls give us.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from taasflow_intent.config import CapabilityConfig
from taasflow_intent.models import ApplyStatus, JobOpening, SourceKind


AGED_DAYS = 45
LONG_AGED_DAYS = 90
ACCELERATION_WINDOW = 30
LOOKBACK_WINDOW = 60


@dataclass
class HiringProfile:
    """Verified hiring facts for one account."""

    active: list[JobOpening] = field(default_factory=list)
    relevant: list[JobOpening] = field(default_factory=list)
    #: Merged duplicates, closed roles, evergreen pipelines, aggregator-only
    #: postings and roles whose application page was never checked.
    duplicates_merged: int = 0
    closed_dropped: int = 0
    evergreen_dropped: int = 0
    aggregator_only_dropped: int = 0
    unchecked: list[JobOpening] = field(default_factory=list)
    internship_only: bool = False
    #: False when no job data was pulled for this account at all.  A
    #: measured zero and an unmeasured zero are different facts, and only
    #: the first one is evidence about the company.
    measured: bool = True

    active_count: int = 0
    relevant_count: int = 0
    departments: tuple[str, ...] = ()
    countries: tuple[str, ...] = ()
    unsupported_countries: tuple[str, ...] = ()
    aged_count: int = 0
    long_aged_count: int = 0
    reposted_count: int = 0
    scarce_skill_clusters: tuple[str, ...] = ()
    added_last_30d: int = 0
    baseline_30d_ago: int = 0
    #: "observed" when the baseline came from our own snapshot history,
    #: "inferred" when it was reconstructed from postings still live today.
    baseline_source: str = "inferred"
    #: Positive means growth.  ``None`` when there is no usable baseline.
    change_pct: float | None = None
    first_seen: date | None = None
    last_seen: date | None = None
    recruiters: int | None = None
    #: Relevant roles per in-house recruiter.  ``None`` when unknown.
    roles_per_recruiter: float | None = None

    def notes(self) -> list[str]:
        notes: list[str] = []
        if self.duplicates_merged:
            notes.append(f"{self.duplicates_merged} duplicate postings consolidated")
        if self.closed_dropped:
            notes.append(f"{self.closed_dropped} closed or broken postings dropped")
        if self.evergreen_dropped:
            notes.append(f"{self.evergreen_dropped} evergreen pipelines dropped")
        if self.aggregator_only_dropped:
            notes.append(
                f"{self.aggregator_only_dropped} aggregator-only postings not "
                "present on the company site were dropped"
            )
        if self.unchecked:
            notes.append(
                f"{len(self.unchecked)} postings had no application-page check "
                "and were not counted as active"
            )
        return notes


def _normalise(text: str) -> str:
    return " ".join(text.lower().split())


def _is_relevant(job: JobOpening, caps: CapabilityConfig) -> bool:
    dept = _normalise(job.department)
    if dept and dept in {d.lower() for d in caps.excluded_departments}:
        return False
    if job.is_internship:
        return False
    if dept and caps.deliverable_departments:
        return dept in {d.lower() for d in caps.deliverable_departments}
    # No department given: fall back to inclusion unless the country is out of
    # scope.  Country handling happens separately so it stays visible.
    return True


def _merge(primary: JobOpening, other: JobOpening) -> JobOpening:
    """Keep the earliest first_seen, the latest last_seen and the best source."""
    better_source = primary
    if other.source is SourceKind.COMPANY_CAREERS and primary.source is not SourceKind.COMPANY_CAREERS:
        better_source = other
    apply_status = primary.apply_status
    if ApplyStatus.OK in (primary.apply_status, other.apply_status):
        apply_status = ApplyStatus.OK
    elif ApplyStatus.BROKEN in (primary.apply_status, other.apply_status):
        apply_status = ApplyStatus.BROKEN
    return JobOpening(
        title=better_source.title,
        source=better_source.source,
        url=better_source.url,
        first_seen=min(primary.first_seen, other.first_seen),
        last_seen=max(primary.last_seen, other.last_seen),
        location=better_source.location or primary.location,
        country=better_source.country or primary.country,
        department=better_source.department or primary.department,
        requisition_id=primary.requisition_id or other.requisition_id,
        apply_status=apply_status,
        is_evergreen=primary.is_evergreen or other.is_evergreen,
        is_internship=primary.is_internship or other.is_internship,
        is_closed=primary.is_closed or other.is_closed,
        repost_count=max(primary.repost_count, other.repost_count),
        skill_family=better_source.skill_family or primary.skill_family,
    )


def deduplicate(openings: list[JobOpening]) -> tuple[list[JobOpening], int]:
    """Collapse postings that describe the same requisition."""
    merged: dict[tuple[str, ...], JobOpening] = {}
    duplicates = 0
    for job in openings:
        key = job.dedupe_key
        if key in merged:
            merged[key] = _merge(merged[key], job)
            duplicates += 1
        else:
            merged[key] = job
    return list(merged.values()), duplicates


def build_profile(
    openings: list[JobOpening],
    *,
    as_of: date,
    caps: CapabilityConfig,
    recruiters: int | None = None,
    baseline_override: int | None = None,
    measured: bool = True,
) -> HiringProfile:
    """Produce verified hiring facts from raw postings.

    ``baseline_override`` is the count of roles we *observed* open 30 days ago
    (see :mod:`taasflow_intent.snapshots`).  It is strictly better than the
    inferred baseline below, which can only see postings that are still live
    today and therefore undercounts a company that filled roles last month.
    """
    profile = HiringProfile(recruiters=recruiters, measured=measured)

    deduped, profile.duplicates_merged = deduplicate(openings)

    # An aggregator posting only counts when the company's own site or a
    # structured provider also carries it — deduplication above is what merges
    # those, so anything still aggregator-sourced is unconfirmed.
    survivors: list[JobOpening] = []
    for job in deduped:
        if job.is_closed or job.apply_status is ApplyStatus.BROKEN:
            profile.closed_dropped += 1
            continue
        if job.is_evergreen:
            profile.evergreen_dropped += 1
            continue
        if job.source is SourceKind.AGGREGATOR:
            profile.aggregator_only_dropped += 1
            continue
        if job.apply_status is not ApplyStatus.OK:
            # Rule 1: not verified active.  Recorded, not counted.
            profile.unchecked.append(job)
            continue
        survivors.append(job)

    profile.active = survivors
    profile.active_count = len(survivors)
    profile.internship_only = bool(survivors) and all(j.is_internship for j in survivors)

    relevant = [j for j in survivors if _is_relevant(j, caps)]
    profile.relevant = relevant
    profile.relevant_count = len(relevant)

    supported = {c.upper() for c in caps.supported_countries}
    countries = {j.country.upper() for j in relevant if j.country}
    profile.countries = tuple(sorted(countries))
    profile.unsupported_countries = tuple(sorted(countries - supported))
    profile.departments = tuple(
        sorted({_normalise(j.department) for j in relevant if j.department})
    )

    profile.aged_count = sum(1 for j in relevant if j.age_days(as_of) >= AGED_DAYS)
    profile.long_aged_count = sum(
        1 for j in relevant if j.age_days(as_of) >= LONG_AGED_DAYS
    )
    profile.reposted_count = sum(1 for j in relevant if j.repost_count > 0)

    clusters: dict[str, int] = {}
    for job in relevant:
        if job.skill_family:
            clusters[job.skill_family] = clusters.get(job.skill_family, 0) + 1
    profile.scarce_skill_clusters = tuple(
        sorted(name for name, count in clusters.items() if count >= 3)
    )

    cutoff = as_of - timedelta(days=ACCELERATION_WINDOW)
    profile.added_last_30d = sum(1 for j in relevant if j.first_seen > cutoff)
    if baseline_override is not None:
        profile.baseline_30d_ago = baseline_override
        profile.baseline_source = "observed"
    else:
        # Fallback: what is still open today that was already open a month ago.
        profile.baseline_30d_ago = sum(1 for j in relevant if j.was_open_on(cutoff))
        profile.baseline_source = "inferred"
    if profile.baseline_30d_ago:
        profile.change_pct = (
            (profile.relevant_count - profile.baseline_30d_ago)
            / profile.baseline_30d_ago
            * 100.0
        )
    elif profile.relevant_count:
        # No baseline at all but roles now: treat as new hiring, not infinite
        # growth.  ``None`` keeps the scorer from inventing a percentage.
        profile.change_pct = None

    if relevant:
        profile.first_seen = min(j.first_seen for j in relevant)
        profile.last_seen = max(j.last_seen for j in relevant)

    if recruiters is not None and recruiters > 0:
        profile.roles_per_recruiter = profile.relevant_count / recruiters
    elif recruiters == 0 and profile.relevant_count:
        profile.roles_per_recruiter = float(profile.relevant_count)

    return profile


def hiring_data_is_stale(profile: HiringProfile, as_of: date, max_age_days: int) -> bool:
    if profile.last_seen is None:
        return True
    return (as_of - profile.last_seen).days > max_age_days
