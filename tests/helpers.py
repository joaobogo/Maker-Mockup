"""Fixture builders shared by the tests."""

from __future__ import annotations

from datetime import date, timedelta

from taasflow_intent.models import (
    Account,
    ApplyStatus,
    Company,
    Evidence,
    JobOpening,
    Person,
    Signal,
    SourceKind,
)

AS_OF = date(2026, 8, 5)


def ago(days: int) -> date:
    return AS_OF - timedelta(days=days)


def job(
    title: str = "Backend Engineer",
    *,
    age: int = 30,
    last_seen: int = 1,
    department: str = "engineering",
    country: str = "US",
    source: SourceKind = SourceKind.COMPANY_CAREERS,
    apply_status: ApplyStatus = ApplyStatus.OK,
    req: str | None = None,
    reposts: int = 0,
    skill: str = "",
    **kwargs,
) -> JobOpening:
    return JobOpening(
        title=title,
        source=source,
        url=f"https://example.com/careers/{title.lower().replace(' ', '-')}-{req or age}",
        first_seen=ago(age),
        last_seen=ago(last_seen),
        location=country,
        country=country,
        department=department,
        requisition_id=req,
        apply_status=apply_status,
        repost_count=reposts,
        skill_family=skill,
        **kwargs,
    )


def evidence(
    source: SourceKind = SourceKind.COMPANY_CAREERS,
    *,
    age: int = 5,
    url: str = "https://example.com/evidence",
    contradicts: bool = False,
    event_key: str | None = None,
) -> Evidence:
    return Evidence(
        source=source,
        url=url,
        observed_at=ago(age),
        snippet="evidence",
        contradicts=contradicts,
        event_key=event_key,
    )


def signal(
    key: str,
    *,
    age: int = 10,
    event_key: str | None = None,
    source: SourceKind = SourceKind.COMPANY_CAREERS,
    url: str | None = None,
) -> Signal:
    return Signal(
        key=key,
        observed_at=ago(age),
        event_key=event_key,
        evidence=(evidence(source, age=age, url=url or f"https://example.com/{key}"),),
    )


def person(
    name: str = "Jane Smith",
    title: str = "VP Talent Acquisition",
    *,
    verified_days_ago: int | None = 2,
    **kwargs,
) -> Person:
    return Person(
        name=name,
        linkedin_url=f"https://www.linkedin.com/in/{name.lower().replace(' ', '-')}",
        title=title,
        company_domain="example.com",
        employment_verified_at=None if verified_days_ago is None else ago(verified_days_ago),
        **kwargs,
    )


def account(
    *,
    segment: str = "series_a_c",
    openings: list[JobOpening] | None = None,
    signals: list[Signal] | None = None,
    people: list[Person] | None = None,
    **company_kwargs,
) -> Account:
    defaults = dict(
        domain="example.com",
        name="Example Inc",
        employee_count=300,
        stage="series_b",
        industry="b2b_saas",
        internal_recruiters=2,
    )
    defaults.update(company_kwargs)
    return Account(
        company=Company(**defaults),
        segment=segment,
        openings=openings if openings is not None else [job(req=f"R{i}", age=30 + i) for i in range(8)],
        signals=signals or [],
        people=people if people is not None else [person()],
    )
