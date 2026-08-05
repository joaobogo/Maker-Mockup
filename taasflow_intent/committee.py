"""Account-first buyer selection.

Section 8 of the brief: rank accounts, then decide who owns the hiring need.
An account produces exactly one primary buyer plus one or two secondary
stakeholders — never five separate "top leads" from the same company.
"""

from __future__ import annotations

import re
from datetime import date

from taasflow_intent.config import SegmentConfig, SignalPolicy
from taasflow_intent.models import BuyerRole, BuyingCommittee, Person


#: Title patterns, most specific first.  Order matters: "VP People Operations"
#: must not match the TA-operations rule before the People rule.
_TITLE_RULES: tuple[tuple[BuyerRole, str], ...] = (
    (BuyerRole.AGENCY_LEADER, r"\b(agency owner|managing director|md,|delivery director)\b"),
    (BuyerRole.TA_OPERATIONS, r"\b(ta operations|talent acquisition operations|recruiting operations|recruitment operations)\b"),
    (BuyerRole.TA_LEAD, r"\b(head of (global )?(talent|talent acquisition|recruiting|recruitment)|vp,? (of )?(talent|talent acquisition|recruiting)|director,? (of )?(talent acquisition|recruiting|recruitment)|talent acquisition (lead|director|manager)|recruiting (lead|director))\b"),
    (BuyerRole.CHRO_PEOPLE, r"\b(chro|chief people officer|chief human resources officer|vp,? (of )?(people|hr|human resources)|head of (people|hr|human resources)|people director|hr director)\b"),
    (BuyerRole.GLOBAL_MOBILITY, r"\b(global mobility|head of mobility)\b"),
    (BuyerRole.COO, r"\b(coo|chief operating officer|operations director|head of operations)\b"),
    (BuyerRole.FOUNDER_CEO, r"\b(founder|co-founder|cofounder|ceo|chief executive)\b"),
    (BuyerRole.PROCUREMENT, r"\b(procurement|sourcing manager|vendor manage|purchasing)\b"),
    (BuyerRole.HIRING_EXEC, r"\b(cto|vp engineering|head of engineering|vp sales|head of sales|chief revenue|chief technology)\b"),
)

#: Fallback ordering used when a segment declares no explicit priority.
DEFAULT_PRIORITY: tuple[BuyerRole, ...] = (
    BuyerRole.TA_LEAD,
    BuyerRole.CHRO_PEOPLE,
    BuyerRole.COO,
    BuyerRole.FOUNDER_CEO,
    BuyerRole.HIRING_EXEC,
    BuyerRole.TA_OPERATIONS,
    BuyerRole.GLOBAL_MOBILITY,
    BuyerRole.AGENCY_LEADER,
    BuyerRole.PROCUREMENT,
)


def classify_title(title: str) -> BuyerRole:
    """Map a free-text job title onto a buyer archetype."""
    text = " ".join(title.lower().split())
    for role, pattern in _TITLE_RULES:
        if re.search(pattern, text):
            return role
    return BuyerRole.OTHER


def with_classified_role(person: Person) -> Person:
    """Return the person with ``role`` filled in from their title if unset."""
    if person.role is not BuyerRole.OTHER:
        return person
    from dataclasses import replace

    return replace(person, role=classify_title(person.title))


def _authority_rank(role: BuyerRole, segment: SegmentConfig) -> int:
    """Lower is better.  Roles outside the segment's list rank last."""
    priority = segment.buyer_priority or DEFAULT_PRIORITY
    try:
        return priority.index(role)
    except ValueError:
        return len(priority) + 1


def person_is_deliverable(
    person: Person, *, as_of: date, policy: SignalPolicy
) -> tuple[bool, str]:
    """Rule 4: employment is checked immediately before delivery."""
    if person.has_left_company:
        return False, "has left the company"
    if person.no_purchasing_influence:
        return False, "no meaningful purchasing influence"
    if not person.linkedin_url:
        return False, "no verified LinkedIn profile"
    age = person.employment_age_days(as_of)
    if age is None:
        return False, "employment never verified"
    if age > policy.employment_recheck_days:
        return False, f"employment last verified {age} days ago"
    return True, ""


def build_committee(
    people: list[Person],
    *,
    segment: SegmentConfig,
    as_of: date,
    policy: SignalPolicy,
    max_secondary: int = 2,
    engaged_urls: tuple[str, ...] | list[str] = (),
) -> BuyingCommittee:
    """Select one primary buyer and up to ``max_secondary`` stakeholders.

    ``engaged_urls`` are people who engaged with TaaSFlow's own LinkedIn
    presence. If one of them is deliverable they become the primary contact
    even when a more senior title exists on the account: you reply to the
    person who spoke to you, and route to their boss afterwards. Ignoring the
    commenter to cold-open their CHRO is how a warm thread gets wasted.
    """
    committee = BuyingCommittee()
    eligible: list[Person] = []

    for raw in people:
        person = with_classified_role(raw)
        ok, reason = person_is_deliverable(person, as_of=as_of, policy=policy)
        if not ok:
            committee.rejected.append((person, reason))
            continue
        if person.role is BuyerRole.OTHER and person.linkedin_url.rstrip(
            "/"
        ) not in {u.rstrip("/") for u in engaged_urls}:
            # An engaged person stays in even with an off-profile title: they
            # started the conversation, and they can route us internally.
            committee.rejected.append((person, "title has no buyer relevance"))
            continue
        eligible.append(person)

    if not eligible:
        return committee

    engaged = {url.rstrip("/") for url in engaged_urls}

    def rank(p: Person) -> tuple[int, int, float, str]:
        # Someone who engaged with us outranks a colder, more senior seat.
        came_to_us = 0 if p.linkedin_url.rstrip("/") in engaged else 1
        return (
            came_to_us,
            _authority_rank(p.role, segment),
            -p.reachability(as_of),
            p.name,
        )

    eligible.sort(key=rank)

    # Procurement is a stakeholder, never the opening contact — the brief
    # reserves it for larger enterprise deals and only alongside a real owner.
    owners = [p for p in eligible if p.role is not BuyerRole.PROCUREMENT]
    if owners:
        committee.primary = owners[0]
    else:
        committee.primary = eligible[0]

    # One person per archetype in the secondary list, so a committee is a
    # committee rather than three variations on the same seat.
    seen_roles = {committee.primary.role}
    for person in eligible:
        if person is committee.primary:
            continue
        if person.role in seen_roles:
            committee.rejected.append((person, f"duplicate of {person.role.value} seat"))
            continue
        if len(committee.secondary) >= max_secondary:
            break
        seen_roles.add(person.role)
        committee.secondary.append(person)

    return committee


def authority_score(committee: BuyingCommittee, segment: SegmentConfig) -> float:
    """0..1 measure of how well the committee matches the segment's buyers."""
    if committee.primary is None:
        return 0.0
    priority = segment.buyer_priority or DEFAULT_PRIORITY
    rank = _authority_rank(committee.primary.role, segment)
    if rank > len(priority):
        return 0.2
    base = 1.0 - (rank / max(1, len(priority)))
    # A named secondary stakeholder makes the account meaningfully easier to
    # work, but cannot rescue a weak primary.
    if committee.secondary:
        base = min(1.0, base + 0.1)
    return round(max(0.0, base), 3)
