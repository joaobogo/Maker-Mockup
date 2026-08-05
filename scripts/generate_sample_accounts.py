#!/usr/bin/env python3
"""Generate the sample account universe used by the demo and the tests.

Dates are written relative to a fixed reference date so the fixture stays
stable: run the engine with ``--as-of 2026-08-05`` to reproduce the numbers in
the README.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

AS_OF = date(2026, 8, 5)
OUT = Path(__file__).resolve().parent.parent / "data" / "sample_accounts.json"


def ago(days: int) -> str:
    return (AS_OF - timedelta(days=days)).isoformat()


def careers_job(
    title: str,
    department: str,
    country: str,
    *,
    age: int,
    last_seen: int = 1,
    reposts: int = 0,
    skill: str = "",
    req: str | None = None,
    apply_status: str = "ok",
    domain: str = "acme.io",
) -> dict:
    slug = title.lower().replace(" ", "-").replace("/", "-")
    return {
        "title": title,
        "source": "company_careers",
        "url": f"https://{domain}/careers/{slug}",
        "first_seen": ago(age),
        "last_seen": ago(last_seen),
        "location": country,
        "country": country,
        "department": department,
        "requisition_id": req,
        "apply_status": apply_status,
        "repost_count": reposts,
        "skill_family": skill,
    }


def acme() -> dict:
    """Strong lead: verified volume, ageing roles, capacity gap, live buyer."""
    openings = [
        # Six engineering roles ageing past 60 days, all needing the same skill.
        careers_job("Senior Backend Engineer", "engineering", "US", age=74, reposts=1, skill="distributed-systems", req="ACM-101"),
        careers_job("Staff Backend Engineer", "engineering", "US", age=70, skill="distributed-systems", req="ACM-102"),
        careers_job("Platform Engineer", "engineering", "GB", age=68, reposts=1, skill="distributed-systems", req="ACM-103"),
        careers_job("Site Reliability Engineer", "engineering", "DE", age=66, skill="distributed-systems", req="ACM-104"),
        careers_job("Senior Data Engineer", "data", "GB", age=64, skill="distributed-systems", req="ACM-105"),
        careers_job("Engineering Manager", "engineering", "US", age=62, req="ACM-106"),
        # Eleven roles opened after the round closed.
        careers_job("Product Manager", "product", "US", age=24, req="ACM-107"),
        careers_job("Senior Product Designer", "design", "GB", age=22, req="ACM-108"),
        careers_job("Enterprise Account Executive", "sales", "US", age=21, req="ACM-109"),
        careers_job("Account Executive, DACH", "sales", "DE", age=20, req="ACM-110"),
        careers_job("Sales Engineer", "sales", "GB", age=18, req="ACM-111"),
        careers_job("Demand Generation Manager", "marketing", "US", age=17, req="ACM-112"),
        careers_job("Customer Success Manager", "customer success", "GB", age=15, req="ACM-113"),
        careers_job("Frontend Engineer", "engineering", "DE", age=14, req="ACM-114"),
        careers_job("Frontend Engineer, Growth", "engineering", "US", age=12, req="ACM-115"),
        careers_job("Financial Analyst", "finance", "US", age=10, req="ACM-116"),
        careers_job("Revenue Operations Lead", "operations", "US", age=8, req="ACM-117"),
        # Twelfth new role, duplicated by the provider feed under a second URL.
        careers_job("Solutions Architect", "engineering", "GB", age=6, req="ACM-118"),
        {
            "title": "Solutions Architect (Remote)",
            "source": "structured_provider",
            "url": "https://provider.example.com/jobs/acme-solutions-architect",
            "first_seen": ago(5),
            "last_seen": ago(1),
            "country": "GB",
            "department": "engineering",
            "requisition_id": "ACM-118",
            "apply_status": "ok",
        },
        # One posting nobody managed to re-check: recorded, never counted.
        careers_job("Head of Legal", "legal", "US", age=30, apply_status="unchecked"),
    ]

    funding_evidence = {
        "source": "news",
        "url": "https://techpress.example.com/acme-series-c",
        "observed_at": ago(40),
        "snippet": "Acme raises $48M Series C to expand across Europe",
        "event_key": "acme-series-c",
    }
    return {
        "segment": "series_a_c",
        "company": {
            "domain": "acme.io",
            "name": "Acme Technologies",
            "employee_count": 420,
            "stage": "series_c",
            "industry": "b2b_saas",
            "countries": ["US", "GB", "DE"],
            "internal_recruiters": 2,
            "uses_agencies": True,
            "ats": "greenhouse",
            "evidence": [
                {
                    "source": "company_website",
                    "url": "https://acme.io/about",
                    "observed_at": ago(3),
                    "snippet": "420 people across three countries",
                }
            ],
        },
        "openings": openings,
        "signals": [
            {
                "key": "abandoned_intake",
                "observed_at": ago(8),
                "evidence": [
                    {
                        "source": "first_party",
                        "url": "https://taasflow.com/intake/session/8812",
                        "observed_at": ago(8),
                        "snippet": "Intake started for 6 engineering roles, abandoned at step 3",
                    }
                ],
            },
            {
                "key": "multi_visitor_same_company",
                "observed_at": ago(6),
                "evidence": [
                    {
                        "source": "first_party",
                        "url": "https://taasflow.com/analytics/visitors/acme.io",
                        "observed_at": ago(6),
                        "snippet": "Three visitors from acme.io, pricing and pilot pages",
                    }
                ],
            },
            # Funding and the hiring cluster it caused share one event key, so
            # they score once and corroborate each other.
            {
                "key": "funding_round",
                "observed_at": ago(40),
                "event_key": "acme-series-c",
                "evidence": [funding_evidence],
            },
            {
                "key": "expansion_hiring_cluster",
                "observed_at": ago(38),
                "event_key": "acme-series-c",
                "evidence": [
                    {
                        "source": "company_website",
                        "url": "https://acme.io/blog/series-c",
                        "observed_at": ago(38),
                        "snippet": "We are opening 20 roles across engineering and go-to-market",
                    }
                ],
            },
            {
                "key": "agency_usage",
                "observed_at": ago(25),
                "evidence": [
                    {
                        "source": "company_careers",
                        "url": "https://acme.io/careers/agency-policy",
                        "observed_at": ago(25),
                        "snippet": "Agency submissions accepted for engineering requisitions",
                    }
                ],
            },
            {
                "key": "buyer_posted_hiring_pain",
                "observed_at": ago(5),
                "person_linkedin_url": "https://www.linkedin.com/in/jane-smith-ta",
                "evidence": [
                    {
                        "source": "linkedin",
                        "url": "https://www.linkedin.com/posts/jane-smith-ta_scaling-recruiting",
                        "observed_at": ago(5),
                        "snippet": "Scaling the recruiting function faster than I can hire recruiters",
                    }
                ],
            },
        ],
        "people": [
            {
                "name": "Jane Smith",
                "linkedin_url": "https://www.linkedin.com/in/jane-smith-ta",
                "title": "VP Talent Acquisition",
                "company_domain": "acme.io",
                "employment_verified_at": ago(2),
                "activity_score": 0.8,
                "linkedin": {
                    "connection_degree": 2,
                    "mutual_connections": 7,
                    "last_activity_at": ago(5),
                    "posts_last_90d": 4,
                    "headline": "VP Talent Acquisition | scaling teams across US/EU",
                    "recent_post_url": "https://www.linkedin.com/posts/jane-smith-ta_scaling-recruiting",
                    "recent_post_summary": "Scaling the recruiting function faster than I can hire recruiters",
                },
                "evidence": [
                    {
                        "source": "contact_db",
                        "url": "https://app.apollo.io/people/jane-smith",
                        "observed_at": ago(2),
                        "snippet": "VP Talent Acquisition, Acme Technologies",
                    }
                ],
            },
            {
                "name": "Daniel Ortiz",
                "linkedin_url": "https://www.linkedin.com/in/daniel-ortiz-coo",
                "title": "Chief Operating Officer",
                "company_domain": "acme.io",
                "employment_verified_at": ago(2),
                "activity_score": 0.4,
                "linkedin": {"connection_degree": 3, "mutual_connections": 1},
            },
            {
                "name": "Priya Raman",
                "linkedin_url": "https://www.linkedin.com/in/priya-raman",
                "title": "Recruiting Coordinator",
                "company_domain": "acme.io",
                "employment_verified_at": ago(2),
                "no_purchasing_influence": True,
            },
        ],
    }


def northwind() -> dict:
    """Real openings, but a hiring freeze is on the record."""
    return {
        "segment": "mid_market",
        "company": {
            "domain": "northwind.com",
            "name": "Northwind Logistics",
            "employee_count": 2200,
            "stage": "public",
            "industry": "logistics",
            "internal_recruiters": 6,
            "hiring_freeze": True,
        },
        "openings": [
            careers_job("Warehouse Systems Engineer", "engineering", "US", age=50, domain="northwind.com"),
            careers_job("Operations Analyst", "operations", "US", age=40, domain="northwind.com"),
        ],
        "signals": [],
        "people": [
            {
                "name": "Alan Reid",
                "linkedin_url": "https://www.linkedin.com/in/alan-reid",
                "title": "VP Talent Acquisition",
                "company_domain": "northwind.com",
                "employment_verified_at": ago(3),
            }
        ],
    }


def lattice_labs() -> dict:
    """Postings exist only on an aggregator — not evidence of hiring."""
    return {
        "segment": "series_a_c",
        "company": {
            "domain": "latticelabs.ai",
            "name": "Lattice Labs",
            "employee_count": 90,
            "stage": "series_a",
            "industry": "ai",
            "internal_recruiters": 1,
        },
        "openings": [
            {
                "title": "Machine Learning Engineer",
                "source": "aggregator",
                "url": "https://jobs.example.com/lattice-ml-engineer",
                "first_seen": ago(20),
                "last_seen": ago(2),
                "country": "US",
                "department": "engineering",
                "apply_status": "ok",
            },
            {
                "title": "Research Scientist",
                "source": "aggregator",
                "url": "https://jobs.example.com/lattice-research-scientist",
                "first_seen": ago(18),
                "last_seen": ago(2),
                "country": "US",
                "department": "engineering",
                "apply_status": "ok",
            },
        ],
        "signals": [],
        "people": [
            {
                "name": "Sam Iyer",
                "linkedin_url": "https://www.linkedin.com/in/sam-iyer",
                "title": "Co-Founder & CEO",
                "company_domain": "latticelabs.ai",
                "employment_verified_at": ago(1),
            }
        ],
    }


def globex() -> dict:
    """Enterprise volume, but the TA team was just expanded — quarantine."""
    openings = [
        careers_job(
            f"Field Engineer {i}",
            "engineering",
            country,
            age=10 + i,
            domain="globex.com",
            req=f"GLX-{200 + i}",
        )
        for i, country in enumerate(["US", "GB", "DE", "FR", "NL", "ES", "PL", "SE"] * 2)
    ]
    return {
        "segment": "enterprise",
        "company": {
            "domain": "globex.com",
            "name": "Globex Industrial",
            "employee_count": 14000,
            "stage": "public",
            "industry": "manufacturing_tech",
            "internal_recruiters": 9,
            "recruiting_team_recently_expanded": True,
            "evidence": [
                {
                    "source": "linkedin",
                    "url": "https://www.linkedin.com/company/globex/posts/ta-team",
                    "observed_at": ago(20),
                    "snippet": "Welcoming four new talent partners to the team",
                }
            ],
        },
        "openings": openings,
        "signals": [
            {
                "key": "decentralised_global_hiring",
                "observed_at": ago(30),
                "evidence": [
                    {
                        "source": "company_careers",
                        "url": "https://globex.com/careers",
                        "observed_at": ago(30),
                        "snippet": "Regional hiring managed by each country office",
                    }
                ],
            }
        ],
        "people": [
            {
                "name": "Marta Kowalski",
                "linkedin_url": "https://www.linkedin.com/in/marta-kowalski",
                "title": "Head of Global Talent Acquisition",
                "company_domain": "globex.com",
                "employment_verified_at": ago(4),
                "activity_score": 0.5,
            }
        ],
    }


def talentbridge() -> dict:
    """A recruiting agency that wandered into the buyer campaign."""
    return {
        "segment": "series_a_c",
        "company": {
            "domain": "talentbridge.io",
            "name": "TalentBridge Recruiting",
            "employee_count": 60,
            "stage": "private",
            "industry": "staffing",
            "is_recruiting_agency": True,
            "internal_recruiters": 25,
        },
        "openings": [
            careers_job("Recruitment Consultant", "people", "GB", age=30, domain="talentbridge.io"),
            careers_job("Delivery Consultant", "people", "GB", age=25, domain="talentbridge.io"),
        ],
        "signals": [],
        "people": [
            {
                "name": "Chris Doyle",
                "linkedin_url": "https://www.linkedin.com/in/chris-doyle",
                "title": "Managing Director",
                "company_domain": "talentbridge.io",
                "employment_verified_at": ago(2),
            }
        ],
    }


def meridian() -> dict:
    """Good company, no current need — the case a blended score would hide."""
    return {
        "segment": "mid_market",
        "company": {
            "domain": "meridianhealth.com",
            "name": "Meridian Health Systems",
            "employee_count": 1800,
            "stage": "private",
            "industry": "healthtech",
            "internal_recruiters": 8,
        },
        "openings": [
            careers_job("Product Manager", "product", "US", age=20, domain="meridianhealth.com", req="MER-1"),
            careers_job("Backend Engineer", "engineering", "US", age=18, domain="meridianhealth.com", req="MER-2"),
            careers_job("QA Engineer", "engineering", "US", age=15, domain="meridianhealth.com", req="MER-3"),
        ],
        "signals": [
            {
                # An 18-month-old round is context, not intent — it expires.
                "key": "funding_round",
                "observed_at": ago(540),
                "evidence": [
                    {
                        "source": "news",
                        "url": "https://techpress.example.com/meridian-series-d",
                        "observed_at": ago(540),
                        "snippet": "Meridian raises $80M",
                    }
                ],
            }
        ],
        "people": [
            {
                "name": "Erica Lund",
                "linkedin_url": "https://www.linkedin.com/in/erica-lund",
                "title": "Director of Talent Acquisition",
                "company_domain": "meridianhealth.com",
                "employment_verified_at": ago(3),
                "activity_score": 0.3,
            }
        ],
    }


def main() -> None:
    accounts = [
        acme(),
        northwind(),
        lattice_labs(),
        globex(),
        talentbridge(),
        meridian(),
    ]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(
        json.dumps({"as_of": AS_OF.isoformat(), "accounts": accounts}, indent=2) + "\n"
    )
    print(f"wrote {len(accounts)} accounts to {OUT}")


if __name__ == "__main__":
    main()
