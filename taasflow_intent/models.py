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
    APOLLO_JOBS = "apollo_jobs"  # Apollo organization job postings
    CONTACT_DB = "contact_db"  # Apollo / ZoomInfo identity records
    NEWS = "news"  # press coverage
    LINKEDIN = "linkedin"  # someone else's profile / post activity
    #: Engagement observed on TaaSFlow's *own* LinkedIn surface — our post, our
    #: page, our profile, our DMs.  This is first-party: it happened on
    #: property we control and we watched it happen.  It is not the same thing
    #: as reading a stranger's post, and the scoring must not treat it as such.
    LINKEDIN_OWNED = "linkedin_owned"
    SALES_NAVIGATOR = "sales_navigator"  # Sales Navigator list / account page
    AGGREGATOR = "aggregator"  # Indeed & friends — never sufficient alone
    INFERRED = "inferred"  # an AI conclusion, always needs corroboration


class ClaimKind(str, Enum):
    """What a piece of evidence is being asked to prove.

    Authority is not a property of a source alone.  LinkedIn is the best
    possible source for what a person's title is and what they posted this
    week, and one of the worst for whether a job is still open.  Judging both
    with one flat list either throws away the LinkedIn signal or lets it
    certify hiring it cannot see.
    """

    HIRING = "hiring"  # roles open, volume, ageing
    IDENTITY = "identity"  # who someone is, where they work
    PERSON_ACTIVITY = "person_activity"  # what a buyer said or did
    COMPANY_EVENT = "company_event"  # funding, expansion, leadership change
    FIRST_PARTY = "first_party"  # our own site and outreach history


#: Which sources may substantiate which claims on their own.
AUTHORITY: dict[ClaimKind, frozenset[SourceKind]] = {
    ClaimKind.HIRING: frozenset(
        {
            SourceKind.FIRST_PARTY,
            SourceKind.CRM,
            SourceKind.COMPANY_CAREERS,
            SourceKind.COMPANY_WEBSITE,
            SourceKind.STRUCTURED_PROVIDER,
            SourceKind.APOLLO_JOBS,
        }
    ),
    ClaimKind.IDENTITY: frozenset(
        {
            SourceKind.CONTACT_DB,
            SourceKind.LINKEDIN,
            SourceKind.LINKEDIN_OWNED,
            SourceKind.SALES_NAVIGATOR,
            SourceKind.COMPANY_WEBSITE,
            SourceKind.CRM,
            SourceKind.FIRST_PARTY,
        }
    ),
    ClaimKind.PERSON_ACTIVITY: frozenset(
        {
            SourceKind.LINKEDIN,
            SourceKind.LINKEDIN_OWNED,
            SourceKind.SALES_NAVIGATOR,
            SourceKind.FIRST_PARTY,
            SourceKind.CRM,
        }
    ),
    ClaimKind.COMPANY_EVENT: frozenset(
        {
            SourceKind.COMPANY_WEBSITE,
            SourceKind.LINKEDIN_OWNED,
            SourceKind.NEWS,
            SourceKind.STRUCTURED_PROVIDER,
            SourceKind.LINKEDIN,
            SourceKind.CRM,
            SourceKind.FIRST_PARTY,
        }
    ),
    # Engagement with our own LinkedIn presence is first-party by the same
    # logic as a visit to our own website: our property, our observation.
    ClaimKind.FIRST_PARTY: frozenset(
        {SourceKind.FIRST_PARTY, SourceKind.CRM, SourceKind.LINKEDIN_OWNED}
    ),
}

#: Sources that can corroborate but never carry a conclusion by themselves.
WEAK_SOURCES = frozenset({SourceKind.AGGREGATOR, SourceKind.INFERRED})

#: Kept for reporting: sources authoritative for the hiring claim.
AUTHORITATIVE_SOURCES = AUTHORITY[ClaimKind.HIRING]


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
    #: What this evidence is offered as proof of.
    claim: ClaimKind = ClaimKind.HIRING
    #: Groups evidence that describes the same real-world event (see
    #: :func:`taasflow_intent.signals.group_events`).
    event_key: str | None = None
    #: Set when this evidence *contradicts* a positive conclusion.
    contradicts: bool = False

    def is_authoritative_for(self, claim: ClaimKind) -> bool:
        return self.source in AUTHORITY[claim]

    @property
    def is_authoritative(self) -> bool:
        """Authoritative for the claim it is actually making."""
        return self.is_authoritative_for(self.claim)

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
    """Whether the role has been confirmed still open.

    Two things can confirm it: re-checking the company's own application page,
    or seeing the posting survive consecutive provider pulls (see
    :mod:`taasflow_intent.snapshots`).  Without a careers-page crawler the
    second is what we have, and it is stronger than a single sighting.
    """

    OK = "ok"  # confirmed live — the only state that counts as active
    BROKEN = "broken"  # 404 / removed / dropped out of the feed: closed
    UNCHECKED = "unchecked"  # seen once, never confirmed; logged as unverifiable


class Verification(str, Enum):
    """How an opening's active status was established."""

    NONE = "none"
    CAREERS_PAGE = "careers_page"  # the application page was fetched
    SNAPSHOT = "snapshot"  # survived consecutive provider pulls
    SINGLE_SIGHTING = "single_sighting"  # one pull only — not yet confirmed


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
    #: How ``apply_status`` was established.
    verification: Verification = Verification.NONE
    #: Number of consecutive provider pulls this posting has appeared in.
    seen_in_pulls: int = 0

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
class LinkedInPresence:
    """How reachable a buyer actually is on LinkedIn.

    When LinkedIn is the outreach channel, "we found the right person" is only
    half the answer — a 3rd-degree contact who has not posted in a year is a
    worse lead than a 2nd-degree contact who posted about hiring on Tuesday.
    """

    connection_degree: int | None = None  # 1, 2 or 3
    mutual_connections: int = 0
    follower_count: int | None = None
    #: Open Profile members can be messaged without a connection or InMail.
    open_profile: bool = False
    inmail_available: bool = False
    last_activity_at: date | None = None
    posts_last_90d: int = 0
    #: They engaged with TaaSFlow's own content, so a thread is already
    #: open. That beats any connection degree: replying where they spoke
    #: to us needs no request, no InMail and no introduction.
    engaged_with_us: bool = False
    headline: str = ""
    #: A recent post worth replying to, as the opening move.
    recent_post_url: str = ""
    recent_post_summary: str = ""

    def days_since_activity(self, as_of: date) -> int | None:
        if self.last_activity_at is None:
            return None
        return (as_of - self.last_activity_at).days

    def reachability(self, as_of: date) -> float:
        """0..1 estimate of being able to start a conversation this week."""
        score = 0.0
        # Route in: how hard is it to get a message in front of them at all.
        if self.engaged_with_us:
            score += 0.45
        elif self.connection_degree == 1:
            score += 0.45
        elif self.connection_degree == 2:
            score += 0.35
        elif self.open_profile or self.inmail_available:
            score += 0.25
        elif self.connection_degree == 3:
            score += 0.1
        if self.mutual_connections >= 5:
            score += 0.15
        elif self.mutual_connections >= 1:
            score += 0.08
        # Signs of life: an inactive profile is a dead channel.
        days = self.days_since_activity(as_of)
        if days is not None:
            if days <= 14:
                score += 0.3
            elif days <= 45:
                score += 0.18
            elif days <= 90:
                score += 0.08
        if self.posts_last_90d >= 3:
            score += 0.1
        elif self.posts_last_90d >= 1:
            score += 0.05
        return round(min(1.0, score), 3)

    @property
    def best_opening_move(self) -> str:
        if self.engaged_with_us and self.recent_post_url:
            return "reply in the thread they started"
        if self.recent_post_url:
            return "reply to their recent post"
        if self.connection_degree == 1:
            return "direct message"
        if self.mutual_connections:
            return "connection request citing a mutual contact"
        if self.open_profile or self.inmail_available:
            return "InMail"
        return "connection request with a note"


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
    #: LinkedIn reachability detail; the outreach channel's own data.
    linkedin: LinkedInPresence = field(default_factory=LinkedInPresence)
    #: Apollo person id, for enrichment and suppression lookups.
    apollo_id: str = ""
    evidence: tuple[Evidence, ...] = ()

    def reachability(self, as_of: date) -> float:
        """Prefer measured LinkedIn presence; fall back to the coarse score."""
        measured = self.linkedin.reachability(as_of)
        return measured if measured > 0 else self.activity_score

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
    lane: "Lane" = None  # type: ignore[assignment]  # defaulted in __post_init__
    openings: list[JobOpening] = field(default_factory=list)
    signals: list[Signal] = field(default_factory=list)
    people: list[Person] = field(default_factory=list)
    #: Free-form provenance for the record itself (list build, Clay run, ...).
    evidence: tuple[Evidence, ...] = ()

    def __post_init__(self) -> None:
        if self.lane is None:
            self.lane = Lane.OUTBOUND

    @property
    def domain(self) -> str:
        return self.company.domain

    @property
    def engaged_person_urls(self) -> list[str]:
        """People who engaged with TaaSFlow's own LinkedIn presence."""
        from taasflow_intent.signals import BRAND_ENGAGEMENT_KEYS

        urls: list[str] = []
        for signal in self.signals:
            if signal.key in BRAND_ENGAGEMENT_KEYS and signal.person_linkedin_url:
                if signal.person_linkedin_url not in urls:
                    urls.append(signal.person_linkedin_url)
        return urls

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


class Lane(str, Enum):
    """Which queue an account is being evaluated in.

    The two lanes ask different questions, so they cannot share one gate:

    * ``OUTBOUND`` — we found them. The burden of proof is on the hiring
      evidence, because nobody has expressed interest yet.
    * ``ENGAGEMENT`` — they came to us. Someone engaged with TaaSFlow's own
      LinkedIn presence, which is the strongest intent signal available and
      needs no corroboration to be real. Hiring evidence is still collected
      and still raises the tier, but requiring it would mean ignoring a person
      who raised their hand until Apollo catches up.
    """

    OUTBOUND = "outbound"
    ENGAGEMENT = "engagement"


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
