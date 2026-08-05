"""The evidence dossier attached to every delivered lead.

Section 7 of the brief lists exactly what a shortlisted prospect must carry.
:class:`LeadDossier` is that list made structural: if a field cannot be filled,
the lead is not deliverable, and :func:`missing_fields` says which one is
absent instead of letting a blank through.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import date
from typing import Any

from taasflow_intent.config import EngineConfig
from taasflow_intent.models import Evidence, ScoredAccount
from taasflow_intent.signals import BRAND_ENGAGEMENT_KEYS, SIGNAL_REGISTRY


@dataclass
class EvidenceCitation:
    label: str
    url: str
    source: str
    observed_at: str
    quote: str = ""

    @classmethod
    def of(cls, evidence: Evidence, label: str = "") -> "EvidenceCitation":
        return cls(
            label=label or evidence.snippet or evidence.source.value.replace("_", " "),
            url=evidence.url,
            source=evidence.source.value,
            observed_at=evidence.observed_at.isoformat(),
            quote=evidence.snippet[:280],
        )


@dataclass
class LeadDossier:
    company_name: str
    company_domain: str
    segment: str  # human-readable label, shown on the card
    segment_key: str = ""  # config key, used to look the segment back up
    lane: str = "outbound"
    # -- buyer ------------------------------------------------------------
    buyer_name: str = ""
    buyer_linkedin_url: str = ""
    buyer_title: str = ""
    buyer_employment_verified_at: str = ""
    secondary_buyers: list[dict[str, str]] = field(default_factory=list)
    # -- how to reach them (LinkedIn is the channel) -----------------------
    buyer_connection_degree: int | None = None
    buyer_mutual_connections: int = 0
    buyer_last_active_days: int | None = None
    buyer_reachability: float = 0.0
    buyer_opening_move: str = ""
    buyer_recent_post_url: str = ""
    buyer_recent_post_summary: str = ""
    # -- the engagement that started it -----------------------------------
    engagement_label: str = ""
    engagement_quote: str = ""
    engagement_url: str = ""
    engagement_days_ago: int | None = None
    engagement_content: str = ""
    # -- hiring facts -----------------------------------------------------
    active_role_count: int = 0
    relevant_role_count: int = 0
    hiring_change_pct: float | None = None
    hiring_change_direction: str = "unknown"
    roles_first_seen: str = ""
    roles_last_seen: str = ""
    departments: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    aged_role_count: int = 0
    internal_recruiters: int | None = None
    # -- triggers and scoring ---------------------------------------------
    trigger: str = ""
    trigger_date: str = ""
    fit_score: int = 0
    intent_score: int = 0
    confidence_score: int = 0
    tier: str = ""
    score_explanation: dict[str, list[str]] = field(default_factory=dict)
    # -- evidence ---------------------------------------------------------
    citations: list[EvidenceCitation] = field(default_factory=list)
    contradictory_evidence: list[EvidenceCitation] = field(default_factory=list)
    could_not_verify: list[str] = field(default_factory=list)
    validation_notes: list[str] = field(default_factory=list)
    # -- action -----------------------------------------------------------
    why_now: list[str] = field(default_factory=list)
    likely_problem: str = ""
    outreach_angle: str = ""
    recommended_action: str = ""
    recheck_on: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


#: Fields every delivered lead must carry, in any lane.
REQUIRED_FIELDS = (
    "company_domain",
    "buyer_linkedin_url",
    "buyer_title",
    "buyer_employment_verified_at",
    "outreach_angle",
    "recheck_on",
)

#: Additional fields required when the lead's claim *is* a hiring claim.
REQUIRED_HIRING_FIELDS = ("roles_last_seen",)


def missing_fields(dossier: LeadDossier) -> list[str]:
    """What stops this lead being deliverable.

    An engagement lead makes no hiring claim — it says "this person came to us
    and here is what they said". Demanding job-posting fields of it would
    reject the strongest signal on the board for failing to prove something it
    never asserted. It must still name a verified person and cite the
    engagement.
    """
    missing = [f for f in REQUIRED_FIELDS if not getattr(dossier, f)]
    if not dossier.citations:
        missing.append("citations")
    if dossier.lane != "engagement":
        missing += [f for f in REQUIRED_HIRING_FIELDS if not getattr(dossier, f)]
        if dossier.relevant_role_count <= 0:
            missing.append("relevant_role_count")
    return missing


def build_dossier(
    scored: ScoredAccount, config: EngineConfig, *, as_of: date | None = None
) -> LeadDossier:
    account = scored.account
    profile = scored.hiring
    committee = scored.committee
    segment = config.segment(account.segment)

    dossier = LeadDossier(
        company_name=account.company.name,
        company_domain=account.company.domain,
        segment=segment.label,
        segment_key=segment.key,
        lane=account.lane.value,
        active_role_count=profile.active_count,
        relevant_role_count=profile.relevant_count,
        hiring_change_pct=(
            round(profile.change_pct, 1) if profile.change_pct is not None else None
        ),
        departments=list(profile.departments),
        countries=list(profile.countries),
        aged_role_count=profile.aged_count,
        internal_recruiters=profile.recruiters,
        fit_score=scored.fit.total,
        intent_score=scored.intent.total,
        confidence_score=scored.confidence.total,
        tier=scored.tier.value if scored.tier else "",
        why_now=list(scored.why_now),
        likely_problem=scored.likely_problem,
        outreach_angle=scored.angle or segment.messaging_angle,
        recommended_action=scored.recommended_action,
        recheck_on=scored.recheck_on.isoformat() if scored.recheck_on else "",
        could_not_verify=list(scored.unverified),
        validation_notes=list(scored.validation_notes),
    )

    if profile.change_pct is None:
        dossier.hiring_change_direction = (
            "new roles, no baseline" if profile.added_last_30d else "flat"
        )
    elif profile.change_pct > 5:
        dossier.hiring_change_direction = "up"
    elif profile.change_pct < -5:
        dossier.hiring_change_direction = "down"
    else:
        dossier.hiring_change_direction = "flat"

    if profile.first_seen:
        dossier.roles_first_seen = profile.first_seen.isoformat()
    if profile.last_seen:
        dossier.roles_last_seen = profile.last_seen.isoformat()

    if committee.primary is not None:
        p = committee.primary
        dossier.buyer_name = p.name
        dossier.buyer_linkedin_url = p.linkedin_url
        dossier.buyer_title = p.title
        dossier.buyer_employment_verified_at = (
            p.employment_verified_at.isoformat() if p.employment_verified_at else ""
        )
        presence = p.linkedin
        reference = as_of or p.employment_verified_at
        dossier.buyer_connection_degree = presence.connection_degree
        dossier.buyer_mutual_connections = presence.mutual_connections
        dossier.buyer_opening_move = presence.best_opening_move
        dossier.buyer_recent_post_url = presence.recent_post_url
        dossier.buyer_recent_post_summary = presence.recent_post_summary
        if reference is not None:
            dossier.buyer_reachability = p.reachability(reference)
            dossier.buyer_last_active_days = presence.days_since_activity(reference)
    dossier.secondary_buyers = [
        {
            "name": p.name,
            "title": p.title,
            "linkedin_url": p.linkedin_url,
            "role": p.role.value,
        }
        for p in committee.secondary
    ]

    # The engagement that started the conversation, quoted verbatim.  On an
    # engagement lead this is the single most useful thing on the card: it is
    # what you reply to.
    engaged = [
        s for s in account.signals if s.key in BRAND_ENGAGEMENT_KEYS and s.citable_evidence
    ]
    if engaged:
        strongest = max(
            engaged,
            key=lambda s: (
                SIGNAL_REGISTRY[s.key].strength,
                s.observed_at,
            ),
        )
        evidence = strongest.citable_evidence[0]
        dossier.engagement_label = SIGNAL_REGISTRY[strongest.key].label
        dossier.engagement_quote = evidence.snippet
        dossier.engagement_url = evidence.url
        dossier.engagement_content = strongest.note
        if as_of is not None:
            dossier.engagement_days_ago = strongest.age_days(as_of)

    # Trigger: the freshest company trigger that actually scored.
    trigger_signals = [
        s
        for s in account.signals
        if (d := SIGNAL_REGISTRY.get(s.key)) and d.factor == "company_trigger"
    ]
    if trigger_signals:
        newest = max(trigger_signals, key=lambda s: s.observed_at)
        dossier.trigger = SIGNAL_REGISTRY[newest.key].label
        dossier.trigger_date = newest.observed_at.isoformat()

    dossier.score_explanation = {
        "fit": scored.fit.explanation(),
        "intent": scored.intent.explanation(),
        "confidence": scored.confidence.explanation(),
    }

    seen: set[str] = set()
    for line in (*scored.intent.all_lines, *scored.fit.all_lines, *scored.confidence.all_lines):
        for ev in line.evidence:
            if not ev.url or ev.url in seen:
                continue
            seen.add(ev.url)
            citation = EvidenceCitation.of(ev, label=line.label)
            if ev.contradicts:
                dossier.contradictory_evidence.append(citation)
            else:
                dossier.citations.append(citation)
    for ev in scored.contradictions:
        if ev.url and ev.url not in seen:
            seen.add(ev.url)
            dossier.contradictory_evidence.append(EvidenceCitation.of(ev))

    return dossier
