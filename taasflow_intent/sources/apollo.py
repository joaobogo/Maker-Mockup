"""Apollo as the company, hiring and identity source.

Apollo prices these endpoints very differently, and that shapes the whole sync:

* ``mixed_companies/search`` — **1 credit per request**, returns up to 100
  companies *with* their active job counts, job titles, locations and headcount
  growth. Roughly 100 companies per credit.
* ``organizations/{id}/job_postings`` — **1 credit per company**. The only way
  to see individual roles.
* ``mixed_people/search`` — identity for the buying committee.

Monitoring 1,000 accounts by pulling job postings for each one costs 1,000
credits a week, which no ordinary plan supports. So the sync is two-staged:
a cheap search-based gate qualifies accounts on data the search response
already contains, and only the accounts that survive it are worth a per-company
credit. :class:`CreditBudget` makes the ceiling explicit and records what was
skipped, because a silently truncated sync looks exactly like a quiet market.

The client is transport-injected, so every mapping here is testable without a
network or an API key.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable

from taasflow_intent.models import (
    ApplyStatus,
    ClaimKind,
    Company,
    Evidence,
    JobOpening,
    LinkedInPresence,
    Person,
    Signal,
    SourceKind,
    Verification,
)


API_ROOT = "https://api.apollo.io/api/v1"


class ApolloError(RuntimeError):
    pass


class CreditExhausted(ApolloError):
    """Raised when a paid call would exceed the cycle's credit ceiling."""


# --------------------------------------------------------------------------
# Credit budget
# --------------------------------------------------------------------------


@dataclass
class CreditBudget:
    """A hard ceiling on paid Apollo calls for one cycle.

    Nothing here guesses at Apollo's own balance — it caps what *we* spend, so
    a sync can never quietly drain an account.
    """

    limit: int
    spent: int = 0
    #: (domain, reason) for every account we could not afford to enrich.
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.spent)

    def can_spend(self, cost: int = 1) -> bool:
        return self.spent + cost <= self.limit

    def spend(self, cost: int = 1, *, on: str = "") -> None:
        if not self.can_spend(cost):
            raise CreditExhausted(
                f"credit ceiling of {self.limit} reached before {on or 'call'}"
            )
        self.spent += cost

    def skip(self, domain: str, reason: str) -> None:
        self.skipped.append((domain, reason))

    def report(self) -> str:
        line = f"{self.spent}/{self.limit} Apollo credits spent"
        if self.skipped:
            line += f"; {len(self.skipped)} account(s) not enriched for budget"
        return line


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------


@dataclass
class ApolloClient:
    """Thin Apollo REST client. Free calls are unmetered; paid calls are gated."""

    api_key: str = ""
    budget: CreditBudget | None = None
    timeout: int = 30
    max_attempts: int = 4
    #: Injected for tests: (method, url, payload) -> parsed JSON.
    transport: Callable[[str, str, dict[str, Any] | None], dict[str, Any]] | None = None
    calls: list[tuple[str, str, dict[str, Any] | None]] = field(default_factory=list)

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        url = f"{API_ROOT}{path}"
        self.calls.append((method, path, payload))
        if self.transport is not None:
            return self.transport(method, url, payload)
        if not self.api_key:
            raise ApolloError("no Apollo API key configured and no transport injected")

        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Content-Type": "application/json",
                "Cache-Control": "no-cache",
                "accept": "application/json",
                "x-api-key": self.api_key,
            },
        )
        delay = 2.0
        last: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.max_attempts:
                    last = exc
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise ApolloError(f"Apollo {method} {path} failed: {exc}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                last = exc
                if attempt == self.max_attempts:
                    break
                time.sleep(delay)
                delay *= 2
        raise ApolloError(f"Apollo {method} {path} failed: {last}")

    def _paid(self, cost: int, on: str) -> None:
        if self.budget is not None:
            self.budget.spend(cost, on=on)

    # -- endpoints ---------------------------------------------------------

    def search_companies(self, **filters: Any) -> dict[str, Any]:
        """1 credit. Returns up to 100 companies *with* their job counts."""
        self._paid(1, "company search")
        return self._request("POST", "/mixed_companies/search", filters)

    def job_postings(self, organization_id: str) -> dict[str, Any]:
        """1 credit per company. The only per-role view."""
        self._paid(1, f"job postings for {organization_id}")
        return self._request(
            "GET", f"/organizations/{organization_id}/job_postings", None
        )

    def search_people(self, **filters: Any) -> dict[str, Any]:
        return self._request("POST", "/mixed_people/search", filters)


# --------------------------------------------------------------------------
# Mapping
# --------------------------------------------------------------------------


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    text = str(value)
    for parser in (
        lambda t: date.fromisoformat(t[:10]),
        lambda t: datetime.strptime(t, "%Y-%m-%dT%H:%M:%S.%fZ").date(),
    ):
        try:
            return parser(text)
        except (ValueError, TypeError):
            continue
    return None


#: Apollo employee-count buckets are strings; the engine wants an integer.
def _employee_count(raw: dict[str, Any]) -> int | None:
    for key in ("estimated_num_employees", "organization_num_employees", "num_employees"):
        value = raw.get(key)
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
    return None


def _stage_from_funding(raw: dict[str, Any]) -> str:
    stage = (raw.get("latest_funding_stage") or "").lower()
    mapping = {
        "series a": "series_a",
        "series b": "series_b",
        "series c": "series_c",
        "seed": "seed",
        "series d": "series_d_plus",
        "series e": "series_d_plus",
        "ipo": "public",
        "public": "public",
    }
    for prefix, value in mapping.items():
        if stage.startswith(prefix):
            return value
    if raw.get("publicly_traded_symbol"):
        return "public"
    return "private"


def company_from_apollo(raw: dict[str, Any], *, observed_on: date) -> Company:
    """Map an Apollo organization/account record onto a :class:`Company`.

    Handles both response buckets: ``organizations`` carries ``primary_domain``
    while already-saved ``accounts`` carry ``domain``.
    """
    domain = raw.get("primary_domain") or raw.get("domain") or ""
    website = raw.get("website_url") or (f"https://{domain}" if domain else "")
    evidence: list[Evidence] = []
    if website:
        evidence.append(
            Evidence(
                source=SourceKind.CONTACT_DB,
                url=website,
                observed_at=observed_on,
                snippet=f"{raw.get('name', domain)} — Apollo organization record",
                claim=ClaimKind.IDENTITY,
            )
        )
    countries: list[str] = []
    if raw.get("country"):
        countries.append(str(raw["country"]))

    return Company(
        domain=domain,
        name=raw.get("name") or domain,
        employee_count=_employee_count(raw),
        stage=_stage_from_funding(raw),
        industry=(raw.get("industry") or "").replace(" ", "_").lower(),
        countries=tuple(countries),
        ats=_detect_ats(raw),
        domain_match_confidence=1.0 if domain else 0.4,
        evidence=tuple(evidence),
    )


def _detect_ats(raw: dict[str, Any]) -> str:
    known = {"greenhouse", "lever", "workday", "ashby", "smartrecruiters", "teamtailor"}
    for tech in raw.get("technology_names") or []:
        name = str(tech).lower().replace(" ", "")
        for ats in known:
            if ats in name:
                return ats
    return ""


def openings_from_apollo(
    postings: list[dict[str, Any]], *, observed_on: date, domain: str = ""
) -> list[JobOpening]:
    """Map Apollo job postings.

    Everything arrives as a single sighting: Apollo says what is live now, not
    whether it was live last week. :mod:`taasflow_intent.snapshots` upgrades
    these to confirmed-active once a second pull agrees.
    """
    out: list[JobOpening] = []
    for raw in postings:
        posted = _parse_date(raw.get("posted_at")) or observed_on
        last_seen = _parse_date(raw.get("last_seen_at")) or observed_on
        city = raw.get("city") or ""
        state = raw.get("state") or ""
        country = raw.get("country") or ""
        location = ", ".join(p for p in (city, state, country) if p)
        out.append(
            JobOpening(
                title=raw.get("title") or "",
                source=SourceKind.APOLLO_JOBS,
                url=raw.get("url") or (f"https://{domain}" if domain else ""),
                first_seen=min(posted, observed_on),
                last_seen=max(last_seen, observed_on),
                location=location,
                country=_country_code(country),
                department=_department_for(raw.get("title") or ""),
                requisition_id=raw.get("id"),
                # Never OK on arrival — one sighting is not confirmation.
                apply_status=ApplyStatus.UNCHECKED,
                verification=Verification.SINGLE_SIGHTING,
                seen_in_pulls=1,
                skill_family=_skill_family_for(raw.get("title") or ""),
            )
        )
    return out


_COUNTRY_CODES = {
    "united states": "US", "usa": "US", "canada": "CA", "united kingdom": "GB",
    "england": "GB", "ireland": "IE", "germany": "DE", "france": "FR",
    "netherlands": "NL", "spain": "ES", "portugal": "PT", "poland": "PL",
    "sweden": "SE", "denmark": "DK", "norway": "NO", "finland": "FI",
    "italy": "IT", "belgium": "BE", "switzerland": "CH", "austria": "AT",
    "brazil": "BR", "mexico": "MX", "india": "IN", "australia": "AU",
}


def _country_code(name: str) -> str:
    if not name:
        return ""
    key = name.strip().lower()
    if len(key) == 2:
        return key.upper()
    return _COUNTRY_CODES.get(key, name.strip()[:2].upper())


_DEPARTMENT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("engineering", ("engineer", "developer", "sre", "devops", "architect", "qa")),
    ("data", ("data scientist", "data engineer", "analytics", "machine learning")),
    ("product", ("product manager", "product owner", "head of product")),
    ("design", ("designer", "ux", "ui research")),
    ("sales", ("account executive", "sales", "business development", "sdr")),
    ("marketing", ("marketing", "demand generation", "growth", "content")),
    ("customer success", ("customer success", "support", "account manager")),
    ("finance", ("finance", "accountant", "controller", "fp&a")),
    ("people", ("recruiter", "talent", "people", "hr ")),
    ("operations", ("operations", "revops", "program manager")),
    ("legal", ("counsel", "legal", "compliance")),
)


def _department_for(title: str) -> str:
    text = f" {title.lower()} "
    for department, keywords in _DEPARTMENT_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return department
    return ""


_SKILL_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("machine-learning", ("machine learning", "ml engineer", "ai engineer")),
    ("data-engineering", ("data engineer", "analytics engineer")),
    ("backend", ("backend", "back-end", "platform engineer", "golang", "python engineer")),
    ("frontend", ("frontend", "front-end", "react")),
    ("devops", ("devops", "sre", "site reliability", "infrastructure")),
    ("security", ("security engineer", "appsec", "infosec")),
    ("enterprise-sales", ("enterprise account executive", "enterprise sales")),
)


def _skill_family_for(title: str) -> str:
    text = title.lower()
    for family, keywords in _SKILL_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return family
    return ""


def person_from_apollo(raw: dict[str, Any], *, observed_on: date) -> Person:
    """Map an Apollo person record. Apollo is authoritative for identity."""
    organization = raw.get("organization") or {}
    linkedin_url = raw.get("linkedin_url") or ""
    evidence: list[Evidence] = []
    if linkedin_url:
        evidence.append(
            Evidence(
                source=SourceKind.CONTACT_DB,
                url=linkedin_url,
                observed_at=observed_on,
                snippet=f"{raw.get('title', '')} — verified via Apollo",
                claim=ClaimKind.IDENTITY,
            )
        )
    return Person(
        name=" ".join(
            p for p in (raw.get("first_name"), raw.get("last_name")) if p
        ) or raw.get("name", ""),
        linkedin_url=linkedin_url,
        title=raw.get("title") or "",
        company_domain=(
            organization.get("primary_domain") or organization.get("domain") or ""
        ),
        # Apollo's record *is* the verification, so it is current as of the pull.
        employment_verified_at=observed_on,
        started_role_at=_parse_date(raw.get("current_employment_started_at")),
        apollo_id=raw.get("id") or "",
        linkedin=LinkedInPresence(headline=raw.get("headline") or ""),
        evidence=tuple(evidence),
    )


# --------------------------------------------------------------------------
# The cheap gate
# --------------------------------------------------------------------------


@dataclass
class CandidateAccount:
    """A company from search, pre-qualified before any per-company spend."""

    domain: str
    organization_id: str
    company: Company
    #: Apollo's own count of active postings — free, and enough to gate on.
    active_job_count: int = 0
    headcount_growth_pct: float | None = None
    job_titles: tuple[str, ...] = ()
    job_locations: tuple[str, ...] = ()
    prequalified: bool = False
    reason: str = ""


def prequalify(
    raw: dict[str, Any],
    *,
    observed_on: date,
    min_jobs: int,
    supported_countries: tuple[str, ...] = (),
) -> CandidateAccount:
    """Decide whether an account is worth a per-company credit.

    Everything used here comes from the search response, which we have already
    paid for in bulk. Nothing is guessed: an account that fails the gate is not
    rejected as a prospect, it is simply not enriched this cycle.
    """
    organization_id = raw.get("organization_id") or raw.get("id") or ""
    company = company_from_apollo(raw, observed_on=observed_on)
    jobs = raw.get("num_jobs") or raw.get("active_job_count") or 0
    try:
        jobs = int(jobs)
    except (TypeError, ValueError):
        jobs = 0

    candidate = CandidateAccount(
        domain=company.domain,
        organization_id=organization_id,
        company=company,
        active_job_count=jobs,
        headcount_growth_pct=raw.get("headcount_growth_percent"),
        job_titles=tuple(raw.get("job_titles") or ()),
        job_locations=tuple(raw.get("job_locations") or ()),
    )

    if not company.domain:
        candidate.reason = "no domain on the Apollo record"
        return candidate
    if not organization_id:
        candidate.reason = "no Apollo organization id"
        return candidate
    if jobs < min_jobs:
        candidate.reason = f"{jobs} active postings, below the gate of {min_jobs}"
        return candidate
    if supported_countries and candidate.job_locations:
        codes = {_country_code(loc.split(",")[-1].strip()) for loc in candidate.job_locations}
        if codes and not (codes & {c.upper() for c in supported_countries}):
            candidate.reason = "all posting locations outside the delivery footprint"
            return candidate

    candidate.prequalified = True
    candidate.reason = f"{jobs} active postings"
    return candidate


def growth_signal(candidate: CandidateAccount, *, observed_on: date) -> Signal | None:
    """Apollo headcount growth, as a company-event signal with its source."""
    growth = candidate.headcount_growth_pct
    if growth is None or growth < 15:
        return None
    return Signal(
        key="rapid_employee_growth",
        observed_at=observed_on,
        note=f"headcount up {growth:.0f}% (Apollo)",
        evidence=(
            Evidence(
                source=SourceKind.CONTACT_DB,
                url=f"https://{candidate.domain}",
                observed_at=observed_on,
                snippet=f"Apollo headcount growth {growth:.0f}%",
                claim=ClaimKind.COMPANY_EVENT,
            ),
        ),
    )
