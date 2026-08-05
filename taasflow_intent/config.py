"""Configuration: segments, weights, thresholds and delivery policy.

Every number the engine uses lives here so that recalibration (section 12 of
the brief) is a config change rather than a code change.  Weights match the
weighted model in the brief exactly; the totals are asserted at import time so
a bad edit fails loudly instead of quietly changing what "87/100" means.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

from taasflow_intent.models import BuyerRole


# --------------------------------------------------------------------------
# Weights
# --------------------------------------------------------------------------

#: ICP Fit — "could this company realistically buy and benefit?"
FIT_WEIGHTS: dict[str, float] = {
    "company_stage": 15,
    "geography": 10,
    "industry": 10,
    "hiring_model": 20,
    "role_coverage": 15,
    "commercial_value": 15,
    "buyer_authority": 15,
}

#: Current Intent — "is there a reason it may buy now?"
INTENT_WEIGHTS: dict[str, float] = {
    "first_party": 25,
    "verified_openings": 20,
    "hiring_acceleration": 15,
    "aged_roles": 15,
    "capacity_gap": 10,
    "company_trigger": 10,
    "buyer_activity": 5,
}

#: Evidence Confidence — "can we substantiate the conclusion?"
CONFIDENCE_WEIGHTS: dict[str, float] = {
    "source_authority": 30,
    "recency": 25,
    "identity_match": 20,
    "corroboration": 15,
    "no_contradiction": 10,
}

#: Intent weights for a stack where LinkedIn *is* the channel and Apollo is the
#: only hiring source.  Two shifts, both forced by what the stack can see:
#:
#: * first-party drops to 10 — without a website pixel there is little to
#:   observe, and a 25-point factor nobody can earn distorts every score;
#: * the buyer's own LinkedIn behaviour rises to 18, and reachability enters at
#:   10, because an unreachable buyer is not a lead on a LinkedIn-only channel.
#:
#: Hiring evidence still outweighs person signals 44 to 28. A LinkedIn post
#: about hiring pain strengthens an account that already has verified roles; it
#: still cannot qualify one on its own.
INTENT_WEIGHTS_LINKEDIN_FIRST: dict[str, float] = {
    "first_party": 10,
    "verified_openings": 20,
    "hiring_acceleration": 12,
    "aged_roles": 12,
    "capacity_gap": 8,
    "company_trigger": 10,
    "buyer_activity": 18,
    "buyer_reachability": 10,
}

#: The MVP profile: LinkedIn is the brand, the channel and the signal.
#:
#: First-party rises to 45 — well above the original 25 — because on this
#: stack "first-party" means someone engaged with TaaSFlow's own LinkedIn
#: presence, which is a stronger and better-evidenced act than an anonymous
#: page view, and because in this lane the engagement *is* the buyer
#: activity rather than something separate to score. Hiring factors
#: shrink, not because hiring evidence stopped mattering but because Apollo
#: credits ration how much of it we can afford; what we do have still counts,
#: and the card says plainly when it is missing.
INTENT_WEIGHTS_LINKEDIN_ONLY: dict[str, float] = {
    "first_party": 45,
    "buyer_reachability": 15,
    "verified_openings": 15,
    "buyer_activity": 8,
    "aged_roles": 7,
    "hiring_acceleration": 4,
    "company_trigger": 4,
    "capacity_gap": 2,
}

#: Named intent-weight profiles, selectable per deployment.
SCORING_PROFILES: dict[str, dict[str, float]] = {
    "default": INTENT_WEIGHTS,
    "linkedin_first": INTENT_WEIGHTS_LINKEDIN_FIRST,
    "linkedin_only": INTENT_WEIGHTS_LINKEDIN_ONLY,
}

for _name, _weights in (
    ("FIT_WEIGHTS", FIT_WEIGHTS),
    ("INTENT_WEIGHTS", INTENT_WEIGHTS),
    ("CONFIDENCE_WEIGHTS", CONFIDENCE_WEIGHTS),
    ("INTENT_WEIGHTS_LINKEDIN_FIRST", INTENT_WEIGHTS_LINKEDIN_FIRST),
    ("INTENT_WEIGHTS_LINKEDIN_ONLY", INTENT_WEIGHTS_LINKEDIN_ONLY),
):
    if round(sum(_weights.values()), 6) != 100:
        raise ValueError(f"{_name} must sum to 100, got {sum(_weights.values())}")


@dataclass
class Thresholds:
    """A prospect reaches Teams only when all three clear their bar."""

    fit: int = 80
    intent: int = 65
    confidence: int = 80


@dataclass
class SegmentConfig:
    """Per-segment criteria.  Segments never share a scoring queue."""

    key: str
    label: str
    #: Inclusive employee-count band.  ``None`` means unbounded on that side.
    min_employees: int | None = None
    max_employees: int | None = None
    stages: tuple[str, ...] = ()
    industries: tuple[str, ...] = ()  # empty means "any industry"
    #: Buyer archetypes for this segment, best-first.
    buyer_priority: tuple[BuyerRole, ...] = ()
    #: Relevant open roles expected before the hiring model looks like a fit.
    min_relevant_openings: int = 5
    #: Relevant roles per in-house recruiter above which capacity looks short.
    capacity_gap_ratio: float = 6.0
    #: Expected annual contract value used for the commercial-value factor.
    expected_acv: int = 0
    min_acv: int = 0
    #: Segment-specific per-score thresholds.
    thresholds: Thresholds = field(default_factory=Thresholds)
    #: Signal keys that matter most for this segment (surfaced in the card).
    priority_signals: tuple[str, ...] = ()
    #: The angle used in the Teams card.
    messaging_angle: str = ""
    #: Extra exclusions on top of the global ones.
    excluded_countries: tuple[str, ...] = ()


DEFAULT_SEGMENTS: dict[str, SegmentConfig] = {
    "series_a_c": SegmentConfig(
        key="series_a_c",
        label="Series A–C",
        min_employees=20,
        max_employees=800,
        stages=("series_a", "series_b", "series_c"),
        buyer_priority=(
            BuyerRole.CHRO_PEOPLE,
            BuyerRole.TA_LEAD,
            BuyerRole.COO,
            BuyerRole.FOUNDER_CEO,
            BuyerRole.HIRING_EXEC,
        ),
        min_relevant_openings=5,
        capacity_gap_ratio=8.0,
        expected_acv=60_000,
        min_acv=25_000,
        priority_signals=(
            "funding_round",
            "rapid_employee_growth",
            "openings_increase_30_60d",
            "low_internal_recruiting_capacity",
        ),
        messaging_angle=(
            "Evidence-ranked shortlists in 7–14 days so the team scales without "
            "building an in-house recruiting function first"
        ),
    ),
    "mid_market": SegmentConfig(
        key="mid_market",
        label="Established mid-market",
        min_employees=500,
        max_employees=5_000,
        stages=("private", "public", "series_d_plus"),
        buyer_priority=(
            BuyerRole.TA_LEAD,
            BuyerRole.CHRO_PEOPLE,
            BuyerRole.TA_OPERATIONS,
            BuyerRole.COO,
            BuyerRole.HIRING_EXEC,
        ),
        min_relevant_openings=8,
        capacity_gap_ratio=6.0,
        expected_acv=120_000,
        min_acv=50_000,
        priority_signals=(
            "multi_department_hiring",
            "aged_roles",
            "reposted_roles",
            "low_internal_recruiting_capacity",
        ),
        messaging_angle=(
            "Overflow capacity across several role families without agency "
            "placement fees, on subscription pricing"
        ),
    ),
    "enterprise": SegmentConfig(
        key="enterprise",
        label="Enterprise",
        min_employees=5_000,
        max_employees=None,
        stages=("public", "private"),
        buyer_priority=(
            BuyerRole.TA_LEAD,
            BuyerRole.CHRO_PEOPLE,
            BuyerRole.TA_OPERATIONS,
            BuyerRole.PROCUREMENT,
        ),
        min_relevant_openings=15,
        capacity_gap_ratio=5.0,
        expected_acv=300_000,
        min_acv=100_000,
        priority_signals=(
            "multi_country_hiring",
            "decentralised_global_hiring",
            "scarce_skill_cluster",
            "ats_change",
        ),
        messaging_angle=(
            "Recurring role portfolios delivered against one evidence standard "
            "across decentralised regional hiring"
        ),
    ),
    "staffing_partner": SegmentConfig(
        key="staffing_partner",
        label="Staffing partners",
        min_employees=5,
        max_employees=2_000,
        buyer_priority=(
            BuyerRole.AGENCY_LEADER,
            BuyerRole.COO,
            BuyerRole.FOUNDER_CEO,
        ),
        min_relevant_openings=3,
        capacity_gap_ratio=10.0,
        expected_acv=80_000,
        min_acv=20_000,
        priority_signals=(
            "major_customer_win",
            "scarce_skill_cluster",
            "new_contract_capacity",
        ),
        messaging_angle=(
            "White-label candidate delivery to cover client commitments the "
            "internal delivery team cannot staff"
        ),
    ),
    "global_hiring": SegmentConfig(
        key="global_hiring",
        label="Global hiring",
        min_employees=50,
        max_employees=None,
        buyer_priority=(
            BuyerRole.COO,
            BuyerRole.CHRO_PEOPLE,
            BuyerRole.GLOBAL_MOBILITY,
            BuyerRole.TA_LEAD,
        ),
        min_relevant_openings=6,
        capacity_gap_ratio=6.0,
        expected_acv=150_000,
        min_acv=50_000,
        priority_signals=(
            "multi_country_hiring",
            "new_market_entry",
            "international_remote_expansion",
            "new_office",
        ),
        messaging_angle=(
            "One delivery partner across countries instead of a different local "
            "agency per market"
        ),
    ),
}

#: The staffing-partner segment buys *from* TaaSFlow, so agencies are only a
#: disqualifier outside it.  Kept here so the rule has one home.
AGENCY_BUYER_SEGMENT = "staffing_partner"


@dataclass
class DeliveryConfig:
    """Section 10: no quota.  A cap, never a floor."""

    max_leads: int = 50
    min_leads: int = 0  # deliberately zero — scarcity is a healthy outcome
    #: While True every passing lead is routed to human review before Teams.
    manual_review_all: bool = True
    webhook_url: str = ""
    #: Days before a delivered account is looked at again.
    recheck_days: int = 21


@dataclass
class CapabilityConfig:
    """What TaaSFlow can actually deliver.  Used by fit and by disqualifiers."""

    supported_countries: tuple[str, ...] = (
        "US", "CA", "GB", "IE", "DE", "FR", "NL", "ES", "PT", "PL",
        "SE", "DK", "NO", "FI", "IT", "BE", "CH", "AT", "BR", "MX",
    )
    deliverable_departments: tuple[str, ...] = (
        "engineering", "product", "data", "design", "sales", "marketing",
        "customer success", "finance", "operations", "people",
    )
    #: Departments we cannot staff well; roles here do not count as relevant.
    excluded_departments: tuple[str, ...] = ("legal", "clinical", "manufacturing")


@dataclass
class SignalPolicy:
    """Freshness and double-counting policy."""

    #: A trigger older than this is context, not current intent.
    trigger_max_age_days: int = 180
    #: First-party activity decays fast — it is a "now" signal.
    first_party_max_age_days: int = 45
    person_signal_max_age_days: int = 60
    hiring_data_max_age_days: int = 14
    #: Employment must have been re-verified within this window at delivery.
    employment_recheck_days: int = 7
    #: Extra confidence points a corroborating source in the same event group
    #: may add, per group.  Corroboration never adds intent.
    corroboration_bonus: float = 5.0
    max_corroboration_bonus: float = 15.0


@dataclass
class LaneConfig:
    """Per-lane gates.

    The engagement lane holds the same fit and confidence bars — we still will
    not pitch a company we cannot serve, and we still need to know who someone
    is. What changes is the intent bar, which is *higher*: a person who engaged
    with us should clear a stronger threshold than one we merely found, since
    the evidence for their interest is direct rather than inferred.
    """

    #: Fit is deliberately lower here and intent deliberately higher. With no
    #: hiring pull, "fit" mostly measures how much we know about the company,
    #: and the hard exclusions (geography, size band, agency, customer,
    #: do-not-contact) do the real qualifying work. Intent is held *above* the
    #: outbound bar because the evidence is direct rather than inferred.
    engagement_thresholds: Thresholds = field(
        default_factory=lambda: Thresholds(fit=55, intent=70, confidence=75)
    )
    #: Days after which an engagement is stale and the lead goes back to
    #: outbound. A comment you reply to three weeks late is a cold open.
    engagement_max_age_days: int = 14
    #: Delivered separately from the outbound queue, and first.
    engagement_first: bool = True


@dataclass
class SyncConfig:
    """Apollo sync policy.

    ``max_credits_per_cycle`` is a spending ceiling, not a target.  Apollo
    charges 1 credit per company for job postings, so an ungated weekly sweep
    of 1,000 accounts costs 1,000 credits — the gate below is what makes
    monitoring affordable.
    """

    max_credits_per_cycle: int = 25
    #: Active postings a company needs before it earns a per-company credit.
    #: Read from the free company-search response, so gating costs nothing.
    min_jobs_gate: int = 5
    #: Company-search pages to sweep (100 companies per page, 1 credit each).
    search_pages: int = 1
    #: Pulls required before a posting counts as confirmed active.
    confirming_pulls: int = 2


@dataclass
class EngineConfig:
    #: Named intent-weight profile; see :data:`SCORING_PROFILES`.
    profile: str = "default"
    segments: dict[str, SegmentConfig] = field(
        default_factory=lambda: dict(DEFAULT_SEGMENTS)
    )
    thresholds: Thresholds = field(default_factory=Thresholds)
    fit_weights: dict[str, float] = field(default_factory=lambda: dict(FIT_WEIGHTS))
    intent_weights: dict[str, float] = field(
        default_factory=lambda: dict(INTENT_WEIGHTS)
    )
    confidence_weights: dict[str, float] = field(
        default_factory=lambda: dict(CONFIDENCE_WEIGHTS)
    )
    delivery: DeliveryConfig = field(default_factory=DeliveryConfig)
    capabilities: CapabilityConfig = field(default_factory=CapabilityConfig)
    signal_policy: SignalPolicy = field(default_factory=SignalPolicy)
    sync: SyncConfig = field(default_factory=SyncConfig)
    lanes: LaneConfig = field(default_factory=LaneConfig)

    @classmethod
    def for_profile(cls, profile: str) -> "EngineConfig":
        """Build a config using one of the named intent-weight profiles."""
        if profile not in SCORING_PROFILES:
            raise KeyError(
                f"unknown profile {profile!r}; known: {sorted(SCORING_PROFILES)}"
            )
        config = cls(profile=profile)
        config.intent_weights = dict(SCORING_PROFILES[profile])
        return config

    def segment(self, key: str) -> SegmentConfig:
        try:
            return self.segments[key]
        except KeyError:
            raise KeyError(
                f"unknown segment {key!r}; known: {sorted(self.segments)}"
            ) from None

    def thresholds_for(self, segment_key: str, lane: str = "outbound") -> Thresholds:
        if lane == "engagement":
            return self.lanes.engagement_thresholds
        seg = self.segments.get(segment_key)
        return seg.thresholds if seg else self.thresholds

    # -- persistence -------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for seg in data["segments"].values():
            seg["buyer_priority"] = [
                r.value if hasattr(r, "value") else r for r in seg["buyer_priority"]
            ]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EngineConfig":
        cfg = cls()
        if "thresholds" in data:
            cfg.thresholds = Thresholds(**data["thresholds"])
        for name in ("fit_weights", "intent_weights", "confidence_weights"):
            if name in data:
                getattr(cfg, name).update(data[name])
        if "delivery" in data:
            cfg.delivery = DeliveryConfig(**data["delivery"])
        if "capabilities" in data:
            caps = {k: tuple(v) for k, v in data["capabilities"].items()}
            cfg.capabilities = CapabilityConfig(**caps)
        if "signal_policy" in data:
            cfg.signal_policy = SignalPolicy(**data["signal_policy"])
        if "sync" in data:
            cfg.sync = SyncConfig(**data["sync"])
        if "lanes" in data:
            lanes = dict(data["lanes"])
            if isinstance(lanes.get("engagement_thresholds"), dict):
                lanes["engagement_thresholds"] = Thresholds(
                    **lanes["engagement_thresholds"]
                )
            cfg.lanes = LaneConfig(**lanes)
        if data.get("profile") and data["profile"] != "default":
            cfg.profile = data["profile"]
            if "intent_weights" not in data:
                cfg.intent_weights = dict(SCORING_PROFILES[cfg.profile])
        for key, raw in (data.get("segments") or {}).items():
            raw = dict(raw)
            raw["buyer_priority"] = tuple(
                BuyerRole(r) for r in raw.get("buyer_priority", ())
            )
            for tup in ("stages", "industries", "priority_signals", "excluded_countries"):
                if tup in raw:
                    raw[tup] = tuple(raw[tup])
            if isinstance(raw.get("thresholds"), dict):
                raw["thresholds"] = Thresholds(**raw["thresholds"])
            cfg.segments[key] = SegmentConfig(**raw)
        return cfg

    @classmethod
    def load(cls, path: str | Path) -> "EngineConfig":
        return cls.from_dict(json.loads(Path(path).read_text()))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, default=str))
