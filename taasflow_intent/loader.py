"""Loading accounts from JSON.

The engine does not fetch anything itself: Clay, PredictLeads, Apollo, Sales
Navigator and the website tracker write into this shape, and the engine reasons
over it.  Keeping ingestion at the edge is what makes the scoring testable and
the orchestration layer replaceable.

Expected shape (one object per account)::

    {
      "segment": "series_a_c",
      "company": {"domain": "acme.com", "name": "Acme", ...},
      "openings": [{"title": "...", "source": "company_careers", ...}],
      "signals":  [{"key": "funding_round", "observed_at": "2026-06-01", ...}],
      "people":   [{"name": "...", "linkedin_url": "...", ...}]
    }
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from taasflow_intent.models import (
    Account,
    ApplyStatus,
    BuyerRole,
    ClaimKind,
    Company,
    CrmState,
    Evidence,
    JobOpening,
    LinkedInPresence,
    Person,
    Signal,
    SourceKind,
)


class LoadError(ValueError):
    pass


def _date(value: Any, field_name: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise LoadError(f"{field_name}: {value!r} is not an ISO date") from None


def _optional_date(value: Any, field_name: str) -> date | None:
    return None if value in (None, "") else _date(value, field_name)


def parse_evidence(raw: dict[str, Any]) -> Evidence:
    try:
        source = SourceKind(raw["source"])
    except (KeyError, ValueError):
        raise LoadError(f"evidence: unknown source {raw.get('source')!r}") from None
    return Evidence(
        source=source,
        url=raw.get("url", ""),
        observed_at=_date(raw.get("observed_at"), "evidence.observed_at"),
        snippet=raw.get("snippet", ""),
        claim=ClaimKind(raw.get("claim", "hiring")),
        event_key=raw.get("event_key"),
        contradicts=bool(raw.get("contradicts", False)),
    )


def _evidence_list(raw: Any) -> tuple[Evidence, ...]:
    return tuple(parse_evidence(e) for e in (raw or []))


def parse_opening(raw: dict[str, Any]) -> JobOpening:
    try:
        source = SourceKind(raw.get("source", "company_careers"))
    except ValueError:
        raise LoadError(f"opening: unknown source {raw.get('source')!r}") from None
    try:
        apply_status = ApplyStatus(raw.get("apply_status", "unchecked"))
    except ValueError:
        raise LoadError(
            f"opening: unknown apply_status {raw.get('apply_status')!r}"
        ) from None
    return JobOpening(
        title=raw["title"],
        source=source,
        url=raw.get("url", ""),
        first_seen=_date(raw.get("first_seen"), "opening.first_seen"),
        last_seen=_date(raw.get("last_seen"), "opening.last_seen"),
        location=raw.get("location", ""),
        country=raw.get("country", ""),
        department=raw.get("department", ""),
        requisition_id=raw.get("requisition_id"),
        apply_status=apply_status,
        is_evergreen=bool(raw.get("is_evergreen", False)),
        is_internship=bool(raw.get("is_internship", False)),
        is_closed=bool(raw.get("is_closed", False)),
        repost_count=int(raw.get("repost_count", 0)),
        skill_family=raw.get("skill_family", ""),
    )


def parse_signal(raw: dict[str, Any]) -> Signal:
    return Signal(
        key=raw["key"],
        observed_at=_date(raw.get("observed_at"), "signal.observed_at"),
        evidence=_evidence_list(raw.get("evidence")),
        event_key=raw.get("event_key"),
        magnitude=raw.get("magnitude"),
        note=raw.get("note", ""),
        person_linkedin_url=raw.get("person_linkedin_url"),
    )


def parse_linkedin(raw: dict[str, Any] | None) -> LinkedInPresence:
    raw = raw or {}
    return LinkedInPresence(
        connection_degree=raw.get("connection_degree"),
        mutual_connections=int(raw.get("mutual_connections", 0)),
        follower_count=raw.get("follower_count"),
        open_profile=bool(raw.get("open_profile", False)),
        inmail_available=bool(raw.get("inmail_available", False)),
        last_activity_at=_optional_date(
            raw.get("last_activity_at"), "linkedin.last_activity_at"
        ),
        posts_last_90d=int(raw.get("posts_last_90d", 0)),
        headline=raw.get("headline", ""),
        recent_post_url=raw.get("recent_post_url", ""),
        recent_post_summary=raw.get("recent_post_summary", ""),
    )


def parse_person(raw: dict[str, Any]) -> Person:
    role = raw.get("role")
    return Person(
        name=raw["name"],
        linkedin_url=raw.get("linkedin_url", ""),
        title=raw.get("title", ""),
        company_domain=raw.get("company_domain", ""),
        role=BuyerRole(role) if role else BuyerRole.OTHER,
        employment_verified_at=_optional_date(
            raw.get("employment_verified_at"), "person.employment_verified_at"
        ),
        has_left_company=bool(raw.get("has_left_company", False)),
        no_purchasing_influence=bool(raw.get("no_purchasing_influence", False)),
        started_role_at=_optional_date(raw.get("started_role_at"), "person.started_role_at"),
        activity_score=float(raw.get("activity_score", 0.0)),
        linkedin=parse_linkedin(raw.get("linkedin")),
        apollo_id=raw.get("apollo_id", ""),
        evidence=_evidence_list(raw.get("evidence")),
    )


def parse_company(raw: dict[str, Any]) -> Company:
    crm_raw = dict(raw.get("crm") or {})
    crm = CrmState(
        is_customer=bool(crm_raw.get("is_customer", False)),
        has_open_opportunity=bool(crm_raw.get("has_open_opportunity", False)),
        do_not_contact=bool(crm_raw.get("do_not_contact", False)),
        known_poor_fit=bool(crm_raw.get("known_poor_fit", False)),
        last_contacted_at=_optional_date(
            crm_raw.get("last_contacted_at"), "crm.last_contacted_at"
        ),
        owner=crm_raw.get("owner", ""),
    )
    return Company(
        domain=raw["domain"],
        name=raw.get("name", raw["domain"]),
        employee_count=raw.get("employee_count"),
        stage=raw.get("stage", ""),
        industry=raw.get("industry", ""),
        countries=tuple(raw.get("countries", ())),
        internal_recruiters=raw.get("internal_recruiters"),
        recruiting_team_recently_expanded=bool(
            raw.get("recruiting_team_recently_expanded", False)
        ),
        hiring_freeze=bool(raw.get("hiring_freeze", False)),
        financial_distress=bool(raw.get("financial_distress", False)),
        is_recruiting_agency=bool(raw.get("is_recruiting_agency", False)),
        parent_domain=raw.get("parent_domain"),
        domain_match_confidence=float(raw.get("domain_match_confidence", 1.0)),
        ats=raw.get("ats", ""),
        uses_agencies=bool(raw.get("uses_agencies", False)),
        crm=crm,
        evidence=_evidence_list(raw.get("evidence")),
    )


def parse_account(raw: dict[str, Any]) -> Account:
    if "company" not in raw:
        raise LoadError("account has no 'company' object")
    if "segment" not in raw:
        raise LoadError(f"account {raw['company'].get('domain')} has no 'segment'")
    return Account(
        company=parse_company(raw["company"]),
        segment=raw["segment"],
        openings=[parse_opening(o) for o in raw.get("openings", [])],
        signals=[parse_signal(s) for s in raw.get("signals", [])],
        people=[parse_person(p) for p in raw.get("people", [])],
        evidence=_evidence_list(raw.get("evidence")),
    )


def load_accounts(path: str | Path) -> list[Account]:
    data = json.loads(Path(path).read_text())
    if isinstance(data, dict):
        data = data.get("accounts", [])
    return [parse_account(item) for item in data]
