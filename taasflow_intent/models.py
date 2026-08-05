"""Core domain objects for the TaaSFlow Buyer Intent Queue.

The engine is account-first: every object hangs off an :class:`Account`, and a
person is only ever evaluated as a member of a qualified account's buying
committee.  Nothing in this module talks to a network or a database — it is the
vocabulary the rest of the engine reasons in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Iterable


# --------------------------------------------------------------------------
# Sources and evidence
# --------------------------------------------------------------------------


class SourceKind(str, Enum):
    """Where a fact came from.  Authority drives the confidence score."""

    FIRST_PARTY = "first_party"  # TaaSFlow site / intake / outreach history
    CRM = "crm"  # our own record of the relationship
    COMPANY_CAREERS = "company_careers"  # the company's own careers page
    COMPANY_WEBSITE = "company_website"  # company site, press room
    STRUCTURED_PROVIDER = "structured_provider"  # PredictLeads / Clay job data
    CONTACT_DB = "contact_db"  # Apollo / ZoomInfo identity records
    NEWS = "news"  # press coverage
    LINKEDIN = "linkedin"  # profile / post activity
    AGGREGATOR = "aggregator"  # Indeed & friends — never sufficient alone
    INFERRED = "inferred"  # an AI conclusion, always needs corroboration


#: Sources that may substantiate a conclusion on their own.
AUTHORITATIVE_SOURCES = frozenset(
    {
        SourceKind.FIRST_PARTY,
        SourceKind.CRM,
        SourceKind.COMPANY_CAREERS,
        SourceKind.COMPANY_WEBSITE,
        SourceKind.STRUCTURED_PROVIDER,
    }
)

#: Sources that can corroborate but never carry a conclusion by themselves.
WEAK_SOURCES = frozenset({SourceKind.AGGREGATOR, SourceKind.INFERRED})


@dataclass(frozen=True)
class Evidence:
    """A single citable fact.

    Every scored conclusion must be traceable to at least one of these.  An
    ``Evidence`` without a ``url`` and an ``observed_at`` cannot support a
    recommendation — :mod:`taasflow_intent.validation` rejects it.
    """

    source: SourceKind
    url: str
    observed_at: date
    snippet: str = ""
    #: Groups evidence that describes the same real-world event (see
    #: :func:`taasflow_intent.signals.group_events`).
    event_key: str | None = None
    #: Set when this evidence *contradicts* a positive conclusion.
    contradicts: bool = False

    @property
    def is_authoritative(self) -> bool:
        return self.source in AUTHORITATIVE_SOURCES

    @property
    def is_citable(self) -> bool:
        return bool(self.url) and self.observed_at is not None

    def age_days(self, as_of: date) -> int:
        return (as_of - self.observed_at).days


# --------------------------------------------------------------------------
# Signals
# --------------------------------------------------------------------------


class Tier(int, Enum):
    """Signal families, in descending order of value to TaaSFlow."""

    DIRECT_INTENT = 1  # first-party TaaSFlow activity
    HIRING_PRESSURE = 2  # confirmed hiring pain
    BUSINESS_TRIGGER = 3  # funding, expansion, leadership change
    PERSON = 4  # decision-maker behaviour
    TECH_OPERATING = 5  # ATS / tooling / process signals


@dataclass(frozen=True)
class Signal:
    """An observed signal attached to an account.

    ``key`` must exist in :data:`taasflow_intent.signals.SIGNAL_REGISTRY`;
    unknown keys are recorded as unverifiable rather than silently scored.
    """

    key: str
    observed_at: date
    evidence: tuple[Evidence, ...] = ()
    #: Identifies the real-world event behind this signal.  Signals that share
    #: an ``event_key`` are collapsed so one event scores once.
    event_key: str | None = None
    #: Optional 0..1 magnitude for signals that have one (e.g. engagement
    #: depth).  ``None`` means "present".
    magnitude: float | None = None
    #: Free-text note surfaced in the lead dossier.
    note: str = ""
    #: Person this signal belongs to, for Tier 4 signals.
    person_linkedin_url: str | None = None

    def age_days(self, as_of: date) -> int:
        return (as_of - self.observed_at).days

    @property
    def citable_evidence(self) -> tuple[Evidence, ...]:
        return tuple(e for e in self.evidence if e.is_citable)


# --------------------------------------------------------------------------
# Hiring data
# --------------------------------------------------------------------------


class ApplyStatus(str, Enum):
    """Result of re-checking the company's own application page."""

    OK = "ok"  # page loads, role is live — the only state that counts as active
    BROKEN = "broken"  # 404 / removed — the role is closed
    UNCHECKED = "unchecked"  # not verified; logged as unverifiable


@dataclass(frozen=True)
class JobOpening:
    """One vacancy as reported by a source.

    Duplicates across sources are collapsed by
    :func:`taasflow_intent.hiring.build_profile`.
    """

    title: str
    source: SourceKind
    url: str
    first_seen: date
    last_seen: date
    location: str = ""
    country: str = ""
    department: str = ""
    requisition_id: str | None = None
    apply_status: ApplyStatus = ApplyStatus.UNCHECKED
    is_evergreen: bool = False  # "always accepting applications" pipelines
    is_internship: bool = False
    is_closed: bool = False
    repost_count: int = 0
    #: Skill tag used to detect several roles competing for one scarce skill.
    skill_family: str = ""

    def age_days(self, as_of: date) -> int:
        return (as_of - self.first_seen).days

    def was_open_on(self, when: date) -> bool:
        return self.first_seen <= when <= self.last_seen

    @property
    def dedupe_key(self) -> tuple[str, ...]:
        """Requisition id wins; otherwise title+location identify the role."""
        if self.requisition_id:
            return ("req", self.requisition_id.strip().lower())
        return (
            "title",
            " ".join(self.title.lower().split()),
            " ".join(self.location.lower().split()),
        )


# --------------------------------------------------------------------------
# People
# --------------------------------------------------------------------------


class BuyerRole(str, Enum):
    """Normalised buyer archetypes, used for committee ranking."""

    TA_LEAD = "ta_lead"  # Head / VP / Director of Talent Acquisition
    CHRO_PEOPLE = "chro_people"  # CHRO, VP People, Head of People
    COO = "coo"
    FOUNDER_CEO = "founder_ceo"
    HIRING_EXEC = "hiring_exec"  # Eng/Sales leader owning the roles
    TA_OPERATIONS = "ta_operations"
    GLOBAL_MOBILITY = "global_mobility"
    AGENCY_LEADER = "agency_leader"  # staffing partner owner / MD / ops director
    PROCUREMENT = "procurement"
    OTHER = "other"


@dataclass(frozen=True)
class Person:
    """A potential member of an account's buying committee."""

    name: str
    linkedin_url: str
    title: str
    company_domain: str
    role: BuyerRole = BuyerRole.OTHER
    #: When employment was last verified.  Must be fresh at delivery time.
    employment_verified_at: date | None = None
    #: True when a source shows the person has left the company.
    has_left_company: bool = False
    #: True when the title carries no budget or vendor-selection influence.
    no_purchasing_influence: bool = False
    #: Date they started the current role, for "new in seat" signals.
    started_role_at: date | None = None
    #: 0..1 estimate of how reachable/active they are on LinkedIn.
    activity_score: float = 0.0
    evidence: tuple[Evidence, ...] = ()

    def employment_age_days(self, as_of: date) -> int | None:
        if self.employment_verified_at is None:
            return None
        return (as_of - self.employment_verified_at).days


# --------------------------------------------------------------------------
# Company and account
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class CrmState:
    """What we already know about the relationship.  Drives suppression."""

    is_customer: bool = False
    has_open_opportunity: bool = False
    do_not_contact: bool = False
    known_poor_fit: bool = False
    last_contacted_at: date | None = None
    owner: str = ""


@dataclass
class Company:
    domain: str
    name: str
    employee_count: int | None = None
    stage: str = ""  # seed / series_a ... / public / private
    industry: str = ""
    countries: tuple[str, ...] = ()  # where the company hires
    #: Number of identifiable in-house recruiters / TA staff.
    internal_recruiters: int | None = None
    #: True when a source shows the TA team was recently grown.
    recruiting_team_recently_expanded: bool = False
    hiring_freeze: bool = False
    financial_distress: bool = False
    is_recruiting_agency: bool = False
    #: Set when this domain is a subsidiary; hiring rolls up to the parent.
    parent_domain: str | None = None
    #: Confidence 0..1 that the domain actually belongs to this company.
    domain_match_confidence: float = 1.0
    ats: str = ""
    uses_agencies: bool = False
    crm: CrmState = field(default_factory=CrmState)
    evidence: tuple[Evidence, ...] = ()


@dataclass
class Account:
    """A company plus everything observed about it in the current cycle."""

    company: Company
    segment: str
    openings: list[JobOpening] = field(default_factory=list)
    signals: list[Signal] = field(default_factory=list)
    people: list[Person] = field(default_factory=list)
    #: Free-form provenance for the record itself (list build, Clay run, ...).
    evidence: tuple[Evidence, ...] = ()

    @property
    def domain(self) -> str:
        return self.company.domain

    def signals_in_tier(self, tier: Tier) -> list[Signal]:
        from taasflow_intent.signals import tier_of  # local import: avoids cycle

        return [s for s in self.signals if tier_of(s.key) is tier]


# --------------------------------------------------------------------------
# Scoring results
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class FactorScore:
    """One line of a score's explanation.

    ``points`` is negative for penalties, which is how negative evidence is
    prevented from being buried under many weak positives.
    """

    key: str
    label: str
    points: float
    max_points: float
    detail: str
    evidence: tuple[Evidence, ...] = ()


@dataclass
class ScoreCard:
    name: str
    factors: list[FactorScore] = field(default_factory=list)
    penalties: list[FactorScore] = field(default_factory=list)
    #: Points actually achievable for this account.  Below 100 when a factor
    #: cannot apply — a net-new account has no first-party activity to earn,
    #: and the brief is explicit that first-party signals are not required.
    #: The score is expressed out of what was achievable so the threshold
    #: means the same thing for every account.
    available_points: float = 100.0
    #: Why ``available_points`` is not 100, surfaced in the explanation.
    availability_note: str = ""

    @property
    def raw_total(self) -> float:
        return sum(f.points for f in self.factors) + sum(
            p.points for p in self.penalties
        )

    @property
    def total(self) -> int:
        scaled = self.raw_total * 100.0 / max(1.0, self.available_points)
        return int(round(max(0.0, min(100.0, scaled))))

    @property
    def all_lines(self) -> list[FactorScore]:
        return [*self.factors, *self.penalties]

    def explanation(self) -> list[str]:
        lines = []
        for f in self.all_lines:
            sign = "+" if f.points >= 0 else ""
            lines.append(f"{f.label}: {sign}{f.points:g}/{f.max_points:g} — {f.detail}")
        if self.availability_note:
            lines.append(
                f"Scored out of {self.available_points:g} achievable points — "
                f"{self.availability_note}"
            )
        return lines


class Disposition(str, Enum):
    """What the engine decided to do with an account."""

    DELIVER = "deliver"  # passed every gate, goes to Teams
    REVIEW = "review"  # conflicting or unverified — human decides
    REJECT = "reject"  # hard disqualifier
    BELOW_THRESHOLD = "below_threshold"  # scored, did not clear the bar


class IntentTier(str, Enum):
    A = "A"
    B = "B"
    C = "C"


@dataclass
class Disqualification:
    code: str
    reason: str
    #: ``reject`` removes the account; ``quarantine`` routes it to review.
    action: str = "reject"
    evidence: tuple[Evidence, ...] = ()


@dataclass
class BuyingCommittee:
    primary: Person | None = None
    secondary: list[Person] = field(default_factory=list)
    rejected: list[tuple[Person, str]] = field(default_factory=list)

    @property
    def members(self) -> list[Person]:
        return ([self.primary] if self.primary else []) + list(self.secondary)


@dataclass
class ScoredAccount:
    """The engine's complete verdict on one account."""

    account: Account
    fit: ScoreCard
    intent: ScoreCard
    confidence: ScoreCard
    committee: BuyingCommittee
    hiring: "object"  # HiringProfile; typed loosely to avoid an import cycle
    disposition: Disposition
    tier: IntentTier | None = None
    disqualifications: list[Disqualification] = field(default_factory=list)
    contradictions: list[Evidence] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)
    validation_notes: list[str] = field(default_factory=list)
    recheck_on: date | None = None
    #: Populated by :mod:`taasflow_intent.pipeline`.
    why_now: list[str] = field(default_factory=list)
    likely_problem: str = ""
    angle: str = ""
    recommended_action: str = ""

    @property
    def composite(self) -> float:
        """Ranking value only.  Gating always uses the three scores separately."""
        return 0.35 * self.fit.total + 0.45 * self.intent.total + 0.20 * self.confidence.total

    def evidence_urls(self) -> list[str]:
        seen: list[str] = []
        for line in (*self.fit.all_lines, *self.intent.all_lines, *self.confidence.all_lines):
            for ev in line.evidence:
                if ev.url and ev.url not in seen:
                    seen.append(ev.url)
        return seen


def latest(dates: Iterable[date | None]) -> date | None:
    present = [d for d in dates if d is not None]
    return max(present) if present else None
