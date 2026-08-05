"""The signal taxonomy, expiry rules and event de-duplication.

Two jobs live here:

1. A registry of every signal the engine understands (Tiers 1–5 of the brief),
   with the intent factor it feeds and how long it stays meaningful.  A signal
   the registry does not know is never scored — it is recorded as unverifiable.
2. Event grouping.  A funding round, a hiring spike, a "we're growing" post and
   twenty new positions are usually *one* event.  Grouping makes one event
   contribute one primary score, with the remaining sources raising confidence
   instead of multiplying intent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from taasflow_intent.models import ClaimKind, Evidence, Signal, Tier


#: What each tier is fundamentally claiming, used to pick the authority rule.
_TIER_CLAIM: dict[Tier, ClaimKind] = {
    Tier.DIRECT_INTENT: ClaimKind.FIRST_PARTY,
    Tier.HIRING_PRESSURE: ClaimKind.HIRING,
    Tier.BUSINESS_TRIGGER: ClaimKind.COMPANY_EVENT,
    Tier.PERSON: ClaimKind.PERSON_ACTIVITY,
    Tier.TECH_OPERATING: ClaimKind.HIRING,
}


@dataclass(frozen=True)
class SignalDefinition:
    key: str
    tier: Tier
    label: str
    #: Which intent factor this signal feeds; ``None`` = confidence/context only.
    factor: str | None
    #: Relative strength inside its factor (0..1).
    strength: float = 0.5
    #: Days after which the signal no longer counts.  Every signal expires.
    ttl_days: int = 180
    #: When True the signal is ignored unless backed by a source authoritative
    #: *for its claim* — LinkedIn qualifies for what a buyer said, not for
    #: whether a role is open.
    requires_authoritative: bool = False
    #: Defaults to the tier's claim when not given.
    claim: ClaimKind | None = None

    @property
    def claim_kind(self) -> ClaimKind:
        return self.claim or _TIER_CLAIM[self.tier]


def _defs(*definitions: SignalDefinition) -> dict[str, SignalDefinition]:
    return {d.key: d for d in definitions}


# -- Tier 1: direct, first-party intent ------------------------------------
# First-party activity outranks anything inferred from LinkedIn.

_TIER1 = _defs(
    SignalDefinition("visited_pricing_page", Tier.DIRECT_INTENT, "Visited pricing page", "first_party", 0.85, 45, True),
    SignalDefinition("visited_pilot_page", Tier.DIRECT_INTENT, "Visited pilot page", "first_party", 0.85, 45, True),
    SignalDefinition("visited_enterprise_page", Tier.DIRECT_INTENT, "Visited enterprise page", "first_party", 0.8, 45, True),
    SignalDefinition("visited_intake_page", Tier.DIRECT_INTENT, "Visited intake page", "first_party", 0.8, 45, True),
    SignalDefinition("abandoned_intake", Tier.DIRECT_INTENT, "Started but did not finish intake", "first_party", 1.0, 45, True),
    SignalDefinition("requested_info", Tier.DIRECT_INTENT, "Requested information", "first_party", 1.0, 60, True),
    SignalDefinition("replied_to_outreach", Tier.DIRECT_INTENT, "Replied to previous outreach", "first_party", 0.95, 90, True),
    SignalDefinition("repeat_content_engagement", Tier.DIRECT_INTENT, "Engaged with TaaSFlow content repeatedly", "first_party", 0.6, 45, True),
    SignalDefinition("prior_sales_conversation", Tier.DIRECT_INTENT, "Previously in a sales conversation", "first_party", 0.9, 365, True),
    SignalDefinition("referral", Tier.DIRECT_INTENT, "Referred by an existing relationship", "first_party", 0.95, 120, True),
    SignalDefinition("resource_download", Tier.DIRECT_INTENT, "Downloaded a hiring resource", "first_party", 0.6, 45, True),
    SignalDefinition("repeat_site_visits", Tier.DIRECT_INTENT, "Returned to the site several times", "first_party", 0.7, 30, True),
    SignalDefinition("multi_visitor_same_company", Tier.DIRECT_INTENT, "Several people from the company visited", "first_party", 0.9, 30, True),
)

# -- Tier 1 (LinkedIn brand engagement) ------------------------------------
# Engagement with TaaSFlow's *own* LinkedIn presence.  These are first-party
# signals, not inferred behaviour: someone chose to interact with us.  Where
# the brand is strong, this is the highest-yield surface available and it costs
# nothing to collect — LinkedIn notifications already contain it.
#
# They all require a LINKEDIN_OWNED (or first-party) source, so an engagement
# nobody actually observed cannot be asserted into existence.

_BRAND_ENGAGEMENT = _defs(
    SignalDefinition("inbound_message", Tier.DIRECT_INTENT, "Sent TaaSFlow a message", "first_party", 1.0, 60, True),
    SignalDefinition("replied_to_taasflow_dm", Tier.DIRECT_INTENT, "Replied to a TaaSFlow message", "first_party", 0.95, 60, True),
    SignalDefinition("commented_taasflow_post", Tier.DIRECT_INTENT, "Commented on a TaaSFlow post", "first_party", 0.9, 45, True),
    SignalDefinition("commented_hiring_pain", Tier.DIRECT_INTENT, "Commented on TaaSFlow hiring content describing their own pain", "first_party", 1.0, 45, True),
    SignalDefinition("shared_taasflow_content", Tier.DIRECT_INTENT, "Shared TaaSFlow content", "first_party", 0.85, 45, True),
    SignalDefinition("accepted_connection", Tier.DIRECT_INTENT, "Accepted a TaaSFlow connection request", "first_party", 0.6, 60, True),
    SignalDefinition("viewed_taasflow_profile", Tier.DIRECT_INTENT, "Viewed a TaaSFlow profile", "first_party", 0.7, 30, True),
    SignalDefinition("reacted_taasflow_post", Tier.DIRECT_INTENT, "Reacted to a TaaSFlow post", "first_party", 0.5, 30, True),
    SignalDefinition("followed_company_page", Tier.DIRECT_INTENT, "Followed the TaaSFlow page", "first_party", 0.6, 90, True),
    SignalDefinition("repeat_brand_engagement", Tier.DIRECT_INTENT, "Engaged with TaaSFlow more than once", "first_party", 0.95, 45, True),
    SignalDefinition("colleague_also_engaged", Tier.DIRECT_INTENT, "A colleague engaged with TaaSFlow too", "first_party", 0.9, 45, True),
)

#: Signals that mean "this person came to us", used to pick the lane and the
#: primary contact.
BRAND_ENGAGEMENT_KEYS: frozenset[str] = frozenset(_BRAND_ENGAGEMENT)


# -- Tier 2: confirmed hiring pressure -------------------------------------
# Most Tier 2 facts are computed from job data in :mod:`taasflow_intent.hiring`
# rather than asserted.  The entries here let a provider assert them directly;
# scoring treats provider assertions as corroboration of the computed facts.

_TIER2 = _defs(
    SignalDefinition("verified_openings", Tier.HIRING_PRESSURE, "Five or more relevant vacancies", "verified_openings", 1.0, 30, True),
    SignalDefinition("openings_increase_30_60d", Tier.HIRING_PRESSURE, "Openings up over 30–60 days", "hiring_acceleration", 1.0, 45, True),
    SignalDefinition("rapid_role_additions", Tier.HIRING_PRESSURE, "Several roles added in a short period", "hiring_acceleration", 0.9, 30, True),
    SignalDefinition("multi_department_hiring", Tier.HIRING_PRESSURE, "Roles open across departments", "verified_openings", 0.7, 30, True),
    SignalDefinition("multi_country_hiring", Tier.HIRING_PRESSURE, "Roles open across countries", "verified_openings", 0.8, 30, True),
    SignalDefinition("reposted_roles", Tier.HIRING_PRESSURE, "Positions repeatedly reposted", "aged_roles", 0.9, 60, True),
    SignalDefinition("aged_roles", Tier.HIRING_PRESSURE, "Important roles open 45–90+ days", "aged_roles", 1.0, 60, True),
    SignalDefinition("scarce_skill_cluster", Tier.HIRING_PRESSURE, "Several roles need the same scarce skill", "aged_roles", 0.8, 60, True),
    SignalDefinition("expansion_hiring_cluster", Tier.HIRING_PRESSURE, "Hiring cluster after expansion or funding", "hiring_acceleration", 0.9, 90, True),
    SignalDefinition("new_contract_capacity", Tier.HIRING_PRESSURE, "New contract requires added capacity", "company_trigger", 0.9, 120, True),
    SignalDefinition("urgent_hiring_language", Tier.HIRING_PRESSURE, "Urgent hiring language in postings", "aged_roles", 0.5, 45, False),
    SignalDefinition("openings_vs_ta_capacity", Tier.HIRING_PRESSURE, "Many vacancies per internal recruiter", "capacity_gap", 1.0, 30, True),
)

# -- Tier 3: business triggers ---------------------------------------------
# Every trigger carries a timestamp; an 18-month-old round scores nothing.

_TIER3 = _defs(
    SignalDefinition("funding_round", Tier.BUSINESS_TRIGGER, "Funding announcement", "company_trigger", 1.0, 180),
    SignalDefinition("new_office", Tier.BUSINESS_TRIGGER, "New office opened", "company_trigger", 0.8, 180),
    SignalDefinition("geographic_expansion", Tier.BUSINESS_TRIGGER, "Geographic expansion", "company_trigger", 0.85, 180),
    SignalDefinition("acquisition_merger", Tier.BUSINESS_TRIGGER, "Acquisition or merger", "company_trigger", 0.8, 180),
    SignalDefinition("major_customer_win", Tier.BUSINESS_TRIGGER, "Major customer or contract win", "company_trigger", 0.9, 120),
    SignalDefinition("product_launch", Tier.BUSINESS_TRIGGER, "Product launch", "company_trigger", 0.6, 120),
    SignalDefinition("new_market_entry", Tier.BUSINESS_TRIGGER, "New market entry", "company_trigger", 0.85, 180),
    SignalDefinition("leadership_expansion", Tier.BUSINESS_TRIGGER, "Leadership team expanded", "company_trigger", 0.6, 120),
    SignalDefinition("new_people_leader", Tier.BUSINESS_TRIGGER, "New HR / People / Talent leader", "company_trigger", 0.95, 120),
    SignalDefinition("new_ceo_or_coo", Tier.BUSINESS_TRIGGER, "New CEO or COO", "company_trigger", 0.8, 120),
    SignalDefinition("seasonal_hiring_cycle", Tier.BUSINESS_TRIGGER, "Seasonal hiring cycle", "company_trigger", 0.5, 90),
    SignalDefinition("recruiter_layoff_restructure", Tier.BUSINESS_TRIGGER, "Restructuring after recruiter layoffs", "company_trigger", 1.0, 180),
    SignalDefinition("rapid_employee_growth", Tier.BUSINESS_TRIGGER, "Rapid employee growth", "company_trigger", 0.85, 120),
    SignalDefinition("international_remote_expansion", Tier.BUSINESS_TRIGGER, "International or remote expansion", "company_trigger", 0.8, 180),
    SignalDefinition("major_project_hiring", Tier.BUSINESS_TRIGGER, "Major project with visible hiring need", "company_trigger", 0.85, 120),
)

# -- Tier 4: person-level signals ------------------------------------------
# These strengthen an already-qualified account; they rarely qualify one.

_TIER4 = _defs(
    SignalDefinition("buyer_posted_hiring_pain", Tier.PERSON, "Buyer posted about hiring difficulty", "buyer_activity", 1.0, 45, True),
    SignalDefinition("buyer_shared_urgent_roles", Tier.PERSON, "Buyer shared urgent vacancies", "buyer_activity", 0.9, 45, True),
    SignalDefinition("buyer_discussed_recruiting_cost", Tier.PERSON, "Buyer discussed recruiting cost, speed or quality", "buyer_activity", 0.85, 60, True),
    SignalDefinition("buyer_engaged_recruiting_content", Tier.PERSON, "Buyer engaged with recruiting/RPO content", "buyer_activity", 0.6, 60, True),
    SignalDefinition("buyer_engaged_competitor", Tier.PERSON, "Buyer engaged with TaaSFlow or a competitor", "buyer_activity", 0.8, 60, True),
    SignalDefinition("buyer_new_in_role", Tier.PERSON, "Recently became Head of Talent / CHRO / COO", "buyer_activity", 0.85, 120, True),
    SignalDefinition("buyer_building_recruiting_function", Tier.PERSON, "Buyer is building a recruiting function", "buyer_activity", 0.9, 90, True),
    SignalDefinition("buyer_growth_objective", Tier.PERSON, "Buyer announced a growth or workforce objective", "buyer_activity", 0.7, 90, True),
    SignalDefinition("buyer_commented_on_hiring_content", Tier.PERSON, "Buyer commented on recruiting content", "buyer_activity", 0.5, 45, True),
    SignalDefinition("buyer_viewed_our_profile", Tier.PERSON, "Buyer viewed a TaaSFlow profile", "buyer_activity", 0.75, 30, True),
    SignalDefinition("mutual_connections", Tier.PERSON, "Mutual connections with TaaSFlow leadership", None, 0.4, 365),
    SignalDefinition("buyer_active_on_linkedin", Tier.PERSON, "Active enough to be reachable", None, 0.3, 60),
)

# -- LinkedIn company-page signals -----------------------------------------
# A company's own LinkedIn page is the company speaking, so it is authoritative
# for company events.  It is never authoritative for whether a role is open —
# `linkedin_job_posts_visible` feeds no factor and can only corroborate.

_LINKEDIN_COMPANY = _defs(
    SignalDefinition("company_page_hiring_post", Tier.BUSINESS_TRIGGER, "Company page posted about hiring", "company_trigger", 0.75, 60, True),
    SignalDefinition("company_page_expansion_post", Tier.BUSINESS_TRIGGER, "Company page announced expansion", "company_trigger", 0.8, 90, True),
    SignalDefinition("linkedin_job_posts_visible", Tier.HIRING_PRESSURE, "Roles visible on the LinkedIn jobs tab", None, 0.4, 30),
    SignalDefinition("linkedin_headcount_growth", Tier.BUSINESS_TRIGGER, "LinkedIn headcount growth", "company_trigger", 0.7, 120, True),
)

# -- Tier 5: technology and operating signals ------------------------------
# Context for the capacity-gap picture; they corroborate rather than lead.

_TIER5 = _defs(
    SignalDefinition("ats_detected", Tier.TECH_OPERATING, "ATS visible on careers infrastructure", None, 0.3, 180),
    SignalDefinition("ats_change", Tier.TECH_OPERATING, "Recently changed or implementing an ATS", "capacity_gap", 0.7, 180),
    SignalDefinition("fragmented_tooling", Tier.TECH_OPERATING, "Separate sourcing, ATS and outreach tools", "capacity_gap", 0.5, 180),
    SignalDefinition("fragmented_hiring_ownership", Tier.TECH_OPERATING, "Job descriptions suggest fragmented ownership", "capacity_gap", 0.5, 120),
    SignalDefinition("careers_page_inconsistencies", Tier.TECH_OPERATING, "Careers page inconsistent or duplicated", "capacity_gap", 0.4, 90),
    SignalDefinition("manager_led_recruiting", Tier.TECH_OPERATING, "Recruiting distributed to department managers", "capacity_gap", 0.7, 180),
    SignalDefinition("decentralised_global_hiring", Tier.TECH_OPERATING, "Cross-border hiring without central TA", "capacity_gap", 0.8, 180),
    SignalDefinition("agency_usage", Tier.TECH_OPERATING, "Heavy agency usage or placement-fee language", "capacity_gap", 0.8, 180),
    SignalDefinition("low_internal_recruiting_capacity", Tier.TECH_OPERATING, "Internal recruiting capacity low vs vacancies", "capacity_gap", 1.0, 90),
)

SIGNAL_REGISTRY: dict[str, SignalDefinition] = {
    **_TIER1,
    **_BRAND_ENGAGEMENT,
    **_TIER2,
    **_TIER3,
    **_TIER4,
    **_TIER5,
    **_LINKEDIN_COMPANY,
}


def definition(key: str) -> SignalDefinition | None:
    return SIGNAL_REGISTRY.get(key)


def tier_of(key: str) -> Tier | None:
    d = SIGNAL_REGISTRY.get(key)
    return d.tier if d else None


# --------------------------------------------------------------------------
# Expiry
# --------------------------------------------------------------------------


@dataclass
class SignalSet:
    """Signals partitioned into what may be scored and what may not."""

    live: list[Signal] = field(default_factory=list)
    expired: list[Signal] = field(default_factory=list)
    unknown: list[Signal] = field(default_factory=list)
    unsupported: list[Signal] = field(default_factory=list)  # weak source only

    def by_factor(self, factor: str) -> list[Signal]:
        out = []
        for s in self.live:
            d = SIGNAL_REGISTRY[s.key]
            if d.factor == factor:
                out.append(s)
        return out

    def notes(self) -> list[str]:
        notes = []
        for s in self.expired:
            notes.append(f"{s.key}: expired (observed {s.observed_at.isoformat()})")
        for s in self.unknown:
            notes.append(f"{s.key}: unknown signal key, not scored")
        for s in self.unsupported:
            notes.append(f"{s.key}: no authoritative source, not scored")
        return notes


def partition_signals(signals: list[Signal], as_of: date) -> SignalSet:
    """Drop signals that expired or lack the source quality they require."""
    out = SignalSet()
    for s in signals:
        d = SIGNAL_REGISTRY.get(s.key)
        if d is None:
            out.unknown.append(s)
            continue
        if s.age_days(as_of) > d.ttl_days:
            out.expired.append(s)
            continue
        if d.requires_authoritative and not any(
            e.is_authoritative_for(d.claim_kind) for e in s.citable_evidence
        ):
            out.unsupported.append(s)
            continue
        out.live.append(s)
    return out


# --------------------------------------------------------------------------
# Event grouping — section 5 of the brief
# --------------------------------------------------------------------------


@dataclass
class EventGroup:
    """Signals that describe one real-world event."""

    event_key: str
    signals: list[Signal] = field(default_factory=list)
    #: The one signal allowed to contribute intent points.
    primary: Signal | None = None

    @property
    def corroborating_sources(self) -> int:
        """Distinct citable sources across the group, minus the primary's own."""
        urls = set()
        for s in self.signals:
            for e in s.citable_evidence:
                urls.add((e.source, e.url))
        return max(0, len(urls) - 1)


@dataclass
class EventMap:
    groups: dict[str, EventGroup] = field(default_factory=dict)
    #: Signal keys suppressed because a stronger sibling already scored.
    suppressed: list[tuple[str, str]] = field(default_factory=list)

    def is_scorable(self, signal: Signal) -> bool:
        """False when a sibling in the same event group is the primary."""
        if not signal.event_key:
            return True
        group = self.groups.get(signal.event_key)
        if group is None or group.primary is None:
            return True
        return group.primary is signal

    def corroboration_for(self, signal: Signal) -> int:
        if not signal.event_key:
            return 0
        group = self.groups.get(signal.event_key)
        return group.corroborating_sources if group else 0

    def total_corroborating_sources(self) -> int:
        return sum(g.corroborating_sources for g in self.groups.values())


def group_events(signals: list[Signal]) -> EventMap:
    """Collapse signals sharing an ``event_key`` down to one scoring primary.

    The primary is the signal with the highest strength; ties break towards the
    lower (more valuable) tier.  Everything else in the group is suppressed for
    intent purposes and instead counted as corroboration by the confidence
    scorer.
    """
    event_map = EventMap()
    for s in signals:
        if not s.event_key:
            continue
        group = event_map.groups.setdefault(s.event_key, EventGroup(s.event_key))
        group.signals.append(s)

    for group in event_map.groups.values():
        def rank(sig: Signal) -> tuple[float, int]:
            d = SIGNAL_REGISTRY[sig.key]
            return (d.strength, -d.tier.value)

        group.primary = max(group.signals, key=rank)
        for s in group.signals:
            if s is not group.primary:
                event_map.suppressed.append((s.key, group.event_key))
    return event_map


def brand_engagement(signals: list[Signal]) -> list[Signal]:
    """Signals showing someone engaged with TaaSFlow's own presence."""
    return [s for s in signals if s.key in BRAND_ENGAGEMENT_KEYS]


def engagement_depth(signals: list[Signal]) -> float:
    """0..1 strength of the strongest brand engagement present."""
    engaged = brand_engagement(signals)
    if not engaged:
        return 0.0
    return max(SIGNAL_REGISTRY[s.key].strength for s in engaged)


def collect_evidence(signals: list[Signal]) -> list[Evidence]:
    seen: set[tuple[str, str]] = set()
    out: list[Evidence] = []
    for s in signals:
        for e in s.citable_evidence:
            fingerprint = (e.source.value, e.url)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            out.append(e)
    return out
