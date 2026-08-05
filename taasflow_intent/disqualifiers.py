"""Hard disqualifiers — section 4 of the brief.

Exclusion rules run *before* scoring.  ``reject`` drops the account entirely;
``quarantine`` routes it to human review, because the difference between "this
is wrong" and "this needs a person to look" matters for the feedback loop.
"""

from __future__ import annotations

from datetime import date

from taasflow_intent.config import AGENCY_BUYER_SEGMENT, EngineConfig
from taasflow_intent.hiring import HiringProfile, hiring_data_is_stale
from taasflow_intent.models import Account, Disqualification, Lane


REJECT = "reject"
QUARANTINE = "quarantine"
#: Recorded on the card, but does not hold the lead back.
NOTE = "note"


def evaluate(
    account: Account,
    profile: HiringProfile,
    config: EngineConfig,
    *,
    as_of: date,
) -> list[Disqualification]:
    """Return every disqualifier that fires.  Empty means the account proceeds."""
    company = account.company
    segment = config.segment(account.segment)
    policy = config.signal_policy
    out: list[Disqualification] = []

    def add(code: str, reason: str, action: str = REJECT) -> None:
        out.append(Disqualification(code=code, reason=reason, action=action))

    # -- relationship and suppression -------------------------------------
    if company.crm.do_not_contact:
        add("do_not_contact", "Do-not-contact record on file")
    if company.crm.is_customer:
        add("existing_customer", "Already a TaaSFlow customer")
    if company.crm.has_open_opportunity:
        add("open_opportunity", "Open opportunity already in progress")
    if company.crm.known_poor_fit:
        add("known_poor_fit", "History shows a poor fit")

    # -- company state -----------------------------------------------------
    if company.hiring_freeze:
        add("hiring_freeze", "Hiring freeze in effect")
    if company.financial_distress:
        add("financial_distress", "Closure or severe financial distress")
    if company.is_recruiting_agency and account.segment != AGENCY_BUYER_SEGMENT:
        add(
            "agency_in_buyer_campaign",
            "Recruiting agency in a buyer campaign; route to the staffing "
            "partner queue instead",
        )
    if company.recruiting_team_recently_expanded and profile.aged_count == 0:
        # Only a disqualifier when nothing else still points at overflow.
        add(
            "ta_team_expanded",
            "Internal recruitment team recently expanded and no aged roles "
            "suggest overflow",
            QUARANTINE,
        )

    # -- hiring evidence ---------------------------------------------------
    # In the engagement lane the person came to us, so absent hiring data is a
    # gap in our research, not evidence they have no need.  It lowers the tier
    # (fewer intent points, a "no verified roles" note on the card) instead of
    # discarding someone who just asked us a question.
    if account.lane is Lane.ENGAGEMENT and profile.relevant_count == 0:
        add(
            "engagement_without_hiring_data",
            "Engaged with TaaSFlow but no verified openings found yet — reply "
            "on the engagement, confirm the hiring need in the conversation",
            NOTE,
        )
    elif profile.active_count == 0:
        if profile.unchecked:
            add(
                "openings_unverified",
                f"{len(profile.unchecked)} postings found but no application "
                "page could be verified",
                QUARANTINE,
            )
        else:
            add("no_active_openings", "No verified active vacancies")
    elif profile.relevant_count == 0 and account.lane is Lane.OUTBOUND:
        add(
            "no_relevant_openings",
            "Active vacancies exist but none are roles TaaSFlow delivers",
        )
    elif (
        profile.relevant_count == 1
        and profile.aged_count == 0
        and account.lane is Lane.OUTBOUND
    ):
        add(
            "single_low_priority_role",
            "Only one low-priority vacancy and no ageing pressure",
        )

    if profile.internship_only and account.lane is Lane.OUTBOUND:
        add("internship_only", "Only internship vacancies are open")

    if (
        profile.aggregator_only_dropped
        and profile.active_count == 0
        and account.lane is Lane.OUTBOUND
    ):
        add(
            "aggregator_only",
            "Postings appear on aggregators but not on the company website",
        )

    if profile.active and hiring_data_is_stale(
        profile, as_of, policy.hiring_data_max_age_days
    ):
        add(
            "stale_hiring_data",
            f"Job data last seen {profile.last_seen} — older than "
            f"{policy.hiring_data_max_age_days} days",
            QUARANTINE,
        )

    # -- geography and capability ------------------------------------------
    supported = {c.upper() for c in config.capabilities.supported_countries}
    if profile.countries and not (set(profile.countries) & supported):
        add(
            "unsupported_geography",
            "All hiring locations are outside TaaSFlow's delivery footprint: "
            + ", ".join(profile.countries),
        )
    excluded = {c.upper() for c in segment.excluded_countries}
    if excluded and set(profile.countries) and set(profile.countries) <= excluded:
        add("segment_excluded_geography", "Locations excluded for this segment")

    # -- size and commercial floor ----------------------------------------
    size = company.employee_count
    if size is not None:
        if segment.min_employees is not None and size < segment.min_employees:
            add(
                "below_segment_size",
                f"{size} employees is below the {segment.label} floor of "
                f"{segment.min_employees}",
            )
        if segment.max_employees is not None and size > segment.max_employees:
            add(
                "above_segment_size",
                f"{size} employees is above the {segment.label} ceiling of "
                f"{segment.max_employees}",
            )

    # -- identity ----------------------------------------------------------
    if company.domain_match_confidence < 0.8:
        add(
            "uncertain_domain_match",
            f"Domain match confidence {company.domain_match_confidence:.0%} — "
            "possible wrong parent company",
            QUARANTINE,
        )
    if company.parent_domain and company.parent_domain != company.domain:
        # Not fatal, but the hiring need may belong to the parent.
        add(
            "subsidiary_resolution",
            f"{company.domain} is a subsidiary of {company.parent_domain}; "
            "confirm which entity owns the hiring",
            QUARANTINE,
        )

    # -- buyers ------------------------------------------------------------
    if not account.people:
        add("no_buyer_identified", "No decision-maker identified", QUARANTINE)

    # Geography and size still apply in both lanes: an engaged person at a
    # company we cannot serve is still a company we cannot serve.

    return out


def worst_action(disqualifications: list[Disqualification]) -> str | None:
    if any(d.action == REJECT for d in disqualifications):
        return REJECT
    if any(d.action == QUARANTINE for d in disqualifications):
        return QUARANTINE
    return None


def notes(disqualifications: list[Disqualification]) -> list[str]:
    """Advisory findings that belong on the card but block nothing."""
    return [d.reason for d in disqualifications if d.action == NOTE]
