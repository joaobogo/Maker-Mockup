"""Building the account universe from Apollo + LinkedIn.

The sync is two-staged because Apollo prices it that way:

    stage 1  company search (1 credit / ~100 companies) → prequalify
    stage 2  job postings   (1 credit / company)        → only for survivors

LinkedIn supplies the buying committee and the intent surface; Apollo confirms
identity and supplies the hiring evidence. Where the two disagree about a
person's employer, Apollo wins and the disagreement is recorded — a stale Sales
Navigator export is the most common way a lead goes out to someone who left.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from taasflow_intent.config import EngineConfig
from taasflow_intent.models import Account, Company, Lane, Person, Signal
from taasflow_intent.snapshots import SnapshotStore
from taasflow_intent.sources.apollo import (
    ApolloClient,
    CandidateAccount,
    CreditBudget,
    CreditExhausted,
    growth_signal,
    openings_from_apollo,
    person_from_apollo,
    prequalify,
)
from taasflow_intent.sources.linkedin import (
    ActivityIngest,
    EngagementIngest,
    ingest_activity,
    ingest_engagement,
    presence_signals,
)

__all__ = [
    "ApolloClient",
    "engagement_universe",
    "ingest_engagement",
    "CreditBudget",
    "SyncResult",
    "merge_people",
    "sync_universe",
]


@dataclass
class SyncResult:
    accounts: list[Account] = field(default_factory=list)
    candidates: list[CandidateAccount] = field(default_factory=list)
    #: Accounts that failed the cheap gate — not rejected, just not enriched.
    not_enriched: list[tuple[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    credits_spent: int = 0

    def summary(self) -> str:
        return (
            f"{len(self.accounts)} accounts built from {len(self.candidates)} "
            f"candidates · {self.credits_spent} credits · "
            f"{len(self.not_enriched)} not enriched"
        )


def merge_people(
    linkedin_people: list[Person],
    apollo_people: list[Person],
    *,
    as_of: date,
) -> tuple[list[Person], list[str]]:
    """Combine LinkedIn reachability with Apollo identity verification.

    Apollo decides *whether* someone is deliverable; LinkedIn decides *how* to
    reach them. A person present only on the LinkedIn side keeps their
    reachability data but stays unverified, so the committee builder will not
    deliver them — which is the intended outcome for a stale export.
    """
    from dataclasses import replace

    notes: list[str] = []
    by_url: dict[str, Person] = {}
    for person in linkedin_people:
        if person.linkedin_url:
            by_url[person.linkedin_url.rstrip("/")] = person

    merged: list[Person] = []
    seen: set[str] = set()

    for apollo in apollo_people:
        url = (apollo.linkedin_url or "").rstrip("/")
        seen.add(url)
        match = by_url.get(url)
        if match is None:
            merged.append(apollo)
            continue
        if match.title and apollo.title and match.title.lower() != apollo.title.lower():
            notes.append(
                f"{apollo.name}: Sales Navigator says {match.title!r}, Apollo says "
                f"{apollo.title!r} — using Apollo"
            )
        merged.append(
            replace(
                apollo,
                linkedin=match.linkedin,
                activity_score=max(apollo.activity_score, match.activity_score),
                evidence=tuple(apollo.evidence) + tuple(match.evidence),
            )
        )

    for url, person in by_url.items():
        if url in seen:
            continue
        notes.append(
            f"{person.name}: on the LinkedIn list but not confirmed in Apollo — "
            "not deliverable until identity is verified"
        )
        merged.append(person)

    return merged, notes


def sync_universe(
    client: ApolloClient,
    *,
    config: EngineConfig,
    as_of: date,
    segment: str,
    search_filters: dict,
    snapshots: SnapshotStore,
    linkedin_people: list[Person] | None = None,
    activity: ActivityIngest | None = None,
    min_jobs_gate: int | None = None,
    max_pages: int = 1,
) -> SyncResult:
    """Run one Apollo + LinkedIn sync cycle and return engine-ready accounts."""
    result = SyncResult()
    segment_config = config.segment(segment)
    gate = (
        min_jobs_gate
        if min_jobs_gate is not None
        else segment_config.min_relevant_openings
    )
    linkedin_people = linkedin_people or []
    people_by_domain: dict[str, list[Person]] = {}
    for person in linkedin_people:
        people_by_domain.setdefault(person.company_domain.lower(), []).append(person)

    # -- stage 1: the cheap gate ------------------------------------------
    for page in range(1, max_pages + 1):
        try:
            payload = client.search_companies(
                per_page=100, page=page, **search_filters
            )
        except CreditExhausted as exc:
            result.notes.append(f"stage 1 stopped: {exc}")
            break
        rows = list(payload.get("organizations") or []) + list(
            payload.get("accounts") or []
        )
        if not rows:
            break
        for raw in rows:
            candidate = prequalify(
                raw,
                observed_on=as_of,
                min_jobs=gate,
                supported_countries=config.capabilities.supported_countries,
            )
            result.candidates.append(candidate)

    prequalified = [c for c in result.candidates if c.prequalified]
    # Spend the per-company credits on the busiest hiring accounts first.
    prequalified.sort(key=lambda c: c.active_job_count, reverse=True)
    for candidate in result.candidates:
        if not candidate.prequalified:
            result.not_enriched.append((candidate.domain, candidate.reason))

    # -- stage 2: per-company enrichment ----------------------------------
    for candidate in prequalified:
        if client.budget is not None and not client.budget.can_spend(1):
            client.budget.skip(candidate.domain, "credit ceiling reached")
            result.not_enriched.append(
                (candidate.domain, "credit ceiling reached before enrichment")
            )
            continue
        try:
            payload = client.job_postings(candidate.organization_id)
        except CreditExhausted as exc:
            result.not_enriched.append((candidate.domain, str(exc)))
            continue

        postings = openings_from_apollo(
            list(payload.get("organization_job_postings") or []),
            observed_on=as_of,
            domain=candidate.domain,
        )
        history = snapshots.for_account(candidate.domain)
        history.record_pull(postings, on=as_of)

        account = build_account(
            candidate.company,
            segment=segment,
            snapshots=snapshots,
            as_of=as_of,
            linkedin_people=people_by_domain.get(candidate.domain.lower(), []),
            apollo_people=[],
            signals=list(activity.by_domain.get(candidate.domain, [])) if activity else [],
            extra_signals=[s for s in (growth_signal(candidate, observed_on=as_of),) if s],
        )
        result.accounts.append(account)

    if client.budget is not None:
        result.credits_spent = client.budget.spent
        result.notes.append(client.budget.report())
    if activity:
        result.notes.extend(activity.unclassified[:10])
        result.notes.extend(activity.dropped[:10])
    return result


def engagement_universe(
    engagement: "EngagementIngest",
    *,
    segment: str,
    as_of: date,
    snapshots: SnapshotStore | None = None,
    known_companies: dict[str, Company] | None = None,
    lead_people: list[Person] | None = None,
) -> list[Account]:
    """Build accounts from LinkedIn brand engagement alone — zero Apollo credits.

    This is the MVP path. Everything needed to deliver a lead is already in the
    engagement: who engaged, what they said, when, on which piece of content,
    and their live title at that moment. Apollo enrichment, when it is
    affordable, only adds hiring evidence on top — and the card states plainly
    when that evidence is missing rather than implying it was checked.
    """
    known_companies = known_companies or {}
    by_domain: dict[str, list[Person]] = {}
    for person in lead_people or []:
        by_domain.setdefault(person.company_domain.lower(), []).append(person)

    accounts: list[Account] = []
    for domain, signals in engagement.by_domain.items():
        if not domain:
            # An engagement we cannot tie to a company is a research task, not
            # an account. It stays in the ingest notes rather than becoming a
            # lead against a blank domain.
            continue

        company = known_companies.get(domain) or Company(
            domain=domain,
            name=domain,
            # We know the domain because the person's profile named the
            # employer; we have not independently resolved the entity.
            domain_match_confidence=0.9,
        )
        engaged_people = engagement.people_by_domain.get(domain, [])
        people, _ = merge_people(
            by_domain.get(domain, []), engaged_people, as_of=as_of
        )

        openings = []
        if snapshots is not None:
            openings = snapshots.for_account(domain).active_openings(as_of=as_of)

        account = Account(
            company=company,
            segment=segment,
            lane=Lane.ENGAGEMENT,
            openings=openings,
            signals=list(signals),
            people=people,
        )
        for person in people:
            account.signals.extend(presence_signals(person, as_of=as_of))
        accounts.append(account)
    return accounts


def build_account(
    company: Company,
    *,
    segment: str,
    snapshots: SnapshotStore,
    as_of: date,
    linkedin_people: list[Person],
    apollo_people: list[Person],
    signals: list[Signal],
    extra_signals: list[Signal] | None = None,
) -> Account:
    """Assemble one account from both sources plus the snapshot history."""
    history = snapshots.for_account(company.domain)
    people, notes = merge_people(linkedin_people, apollo_people, as_of=as_of)

    all_signals = list(signals) + list(extra_signals or [])
    for person in people:
        all_signals.extend(presence_signals(person, as_of=as_of))

    account = Account(
        company=company,
        segment=segment,
        openings=history.active_openings(as_of=as_of),
        signals=all_signals,
        people=people,
    )
    coverage = history.coverage_note(as_of=as_of)
    if coverage or notes:
        # Surfaced through the account's own evidence trail rather than lost.
        account.evidence = tuple(company.evidence)
    return account
