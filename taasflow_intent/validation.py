"""Two-stage AI validation.

Stage 1 (research) collects and classifies facts.  It is not allowed to reach a
recommendation without URLs and dates — :func:`check_research_output` enforces
that mechanically rather than trusting the prompt.

Stage 2 (validation) tries to *disprove* the recommendation.  The eight
questions from the brief run as deterministic rules against the same data the
scorer used, so the pipeline works with no model attached; an LLM can be bolted
on through :class:`LLMClient` to add judgement on top, never instead.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import Enum
from typing import Protocol

from taasflow_intent.config import EngineConfig
from taasflow_intent.hiring import HiringProfile
from taasflow_intent.models import (
    Account,
    BuyingCommittee,
    Disposition,
    Evidence,
    Lane,
    ScoredAccount,
)
from taasflow_intent.signals import BRAND_ENGAGEMENT_KEYS, SIGNAL_REGISTRY


class CheckResult(str, Enum):
    PASS = "pass"
    REVIEW = "review"
    FAIL = "fail"


@dataclass
class Check:
    name: str
    result: CheckResult
    detail: str

    @property
    def ok(self) -> bool:
        return self.result is CheckResult.PASS


@dataclass
class ValidationReport:
    checks: list[Check] = field(default_factory=list)

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if c.result is CheckResult.FAIL]

    @property
    def needs_review(self) -> list[Check]:
        return [c for c in self.checks if c.result is CheckResult.REVIEW]

    @property
    def disposition(self) -> Disposition:
        if self.failed:
            return Disposition.REJECT
        if self.needs_review:
            return Disposition.REVIEW
        return Disposition.DELIVER

    def notes(self) -> list[str]:
        return [
            f"[{c.result.value}] {c.name}: {c.detail}"
            for c in self.checks
            if c.result is not CheckResult.PASS
        ]


# --------------------------------------------------------------------------
# Stage 1 — research output contract
# --------------------------------------------------------------------------


@dataclass
class ResearchOutput:
    """What the research agent must return before anything is scored."""

    domain: str
    claims: list[dict]  # each: {"statement": str, "url": str, "observed_at": "YYYY-MM-DD"}
    unverified: list[str] = field(default_factory=list)


def check_research_output(output: ResearchOutput) -> list[str]:
    """Reject research that draws conclusions without citations.

    Returns a list of problems; empty means the output may be used.
    """
    problems: list[str] = []
    if not output.domain:
        problems.append("research output has no company domain")
    if not output.claims:
        problems.append("research output contains no cited claims")
    for i, claim in enumerate(output.claims):
        statement = (claim.get("statement") or "").strip()
        if not statement:
            problems.append(f"claim {i}: empty statement")
        if not (claim.get("url") or "").strip():
            problems.append(f"claim {i} ({statement[:40]!r}): no source URL")
        raw_date = (claim.get("observed_at") or "").strip()
        if not raw_date:
            problems.append(f"claim {i} ({statement[:40]!r}): no observation date")
            continue
        try:
            date.fromisoformat(raw_date)
        except ValueError:
            problems.append(f"claim {i}: observation date {raw_date!r} is not a date")
    return problems


RESEARCH_PROMPT = """\
You are the TaaSFlow research agent. Collect and classify facts about the
account below. You may not draw a conclusion, assign a score, or recommend
outreach.

Return JSON: {{"domain": str, "claims": [{{"statement": str, "url": str,
"observed_at": "YYYY-MM-DD"}}], "unverified": [str]}}

Rules:
- Every claim needs a URL you actually read and the date you observed it.
- Job openings count only from the company's own careers page or a structured
  provider. Aggregator listings are not evidence.
- Anything you could not verify goes in "unverified" — never into "claims".
- Do not infer. If you did not read it, it is unverified.

Account: {domain} ({name}), segment {segment}
Known open roles: {openings}
Known signals: {signals}
"""

VALIDATION_PROMPT = """\
You are the TaaSFlow validation agent. Your job is to DISPROVE the
recommendation below, not to agree with it. Answer each question with
pass / review / fail and one sentence of justification citing a URL.

1. Is every cited job still active on the company's own application page?
2. Are any of the openings duplicates of one another?
3. Has the named person left the company or changed role?
4. Is the "new role" actually an advisory, board or fractional position?
5. Is the funding or trigger old enough to be context rather than intent?
6. Does the company already have enough internal recruiters for this volume?
7. Is there a more appropriate buyer than the one selected?
8. Are several of the cited signals really one event?

Recommendation:
{recommendation}

Evidence:
{evidence}
"""


class LLMClient(Protocol):
    """Minimal interface so any model provider can be plugged in."""

    def complete(self, prompt: str) -> str:  # pragma: no cover - protocol
        ...


# --------------------------------------------------------------------------
# Stage 2 — deterministic adversarial checks
# --------------------------------------------------------------------------


def validate(
    account: Account,
    profile: HiringProfile,
    committee: BuyingCommittee,
    config: EngineConfig,
    *,
    as_of: date,
    suppressed_events: list[tuple[str, str]] | None = None,
    contradictions: list[Evidence] | None = None,
) -> ValidationReport:
    """Run the eight refutation checks.  Anything unresolved goes to review."""
    report = ValidationReport()
    policy = config.signal_policy
    segment = config.segment(account.segment)
    suppressed_events = suppressed_events or []
    contradictions = contradictions or []

    # 1. Are the jobs still active?
    if not getattr(profile, "measured", True):
        report.checks.append(
            Check(
                "jobs_still_active",
                CheckResult.PASS,
                "no job data pulled yet — no hiring claim is being made",
            )
        )
    elif not profile.relevant:
        report.checks.append(
            Check("jobs_still_active", CheckResult.FAIL, "no verified active roles remain")
        )
    elif len(profile.unchecked) > max(2, 0.25 * profile.relevant_count):
        # A handful of unchecked postings alongside many verified ones is
        # recorded, not fatal; unchecked postings *dominating* the picture is.
        report.checks.append(
            Check(
                "jobs_still_active",
                CheckResult.REVIEW,
                f"{len(profile.unchecked)} of {profile.relevant_count + len(profile.unchecked)} "
                "postings never had their application page checked",
            )
        )
    else:
        report.checks.append(
            Check(
                "jobs_still_active",
                CheckResult.PASS,
                f"{len(profile.relevant)} roles verified live on the company site",
            )
        )

    # 2. Duplicates.
    if profile.duplicates_merged and profile.relevant_count <= 2:
        report.checks.append(
            Check(
                "duplicate_roles",
                CheckResult.REVIEW,
                f"{profile.duplicates_merged} duplicates merged, leaving only "
                f"{profile.relevant_count} distinct roles",
            )
        )
    else:
        report.checks.append(
            Check(
                "duplicate_roles",
                CheckResult.PASS,
                f"{profile.duplicates_merged} duplicate posting(s) consolidated",
            )
        )

    # 3. Did the person leave?
    if committee.primary is None:
        report.checks.append(
            Check("person_employment", CheckResult.FAIL, "no deliverable buyer identified")
        )
    else:
        age = committee.primary.employment_age_days(as_of)
        if age is None or age > policy.employment_recheck_days:
            report.checks.append(
                Check(
                    "person_employment",
                    CheckResult.FAIL,
                    f"employment for {committee.primary.name} not verified within "
                    f"{policy.employment_recheck_days} days",
                )
            )
        else:
            report.checks.append(
                Check(
                    "person_employment",
                    CheckResult.PASS,
                    f"{committee.primary.name} verified in seat {age} day(s) ago",
                )
            )

    # 4. Advisory / fractional titles masquerading as a new role.
    advisory_terms = ("advisor", "adviser", "board member", "fractional", "interim")
    advisory = [
        p
        for p in committee.members
        if any(term in p.title.lower() for term in advisory_terms)
    ]
    if advisory:
        report.checks.append(
            Check(
                "advisory_role",
                CheckResult.REVIEW,
                "advisory/fractional title(s): "
                + ", ".join(f"{p.name} — {p.title}" for p in advisory),
            )
        )
    else:
        report.checks.append(
            Check("advisory_role", CheckResult.PASS, "no advisory or fractional titles")
        )

    # 5. Is the trigger actually old?
    triggers = [
        s
        for s in account.signals
        if (d := SIGNAL_REGISTRY.get(s.key)) and d.factor == "company_trigger"
    ]
    if triggers:
        freshest = min(s.age_days(as_of) for s in triggers)
        if freshest > policy.trigger_max_age_days:
            report.checks.append(
                Check(
                    "trigger_recency",
                    CheckResult.REVIEW,
                    f"freshest trigger is {freshest} days old — context, not intent",
                )
            )
        else:
            report.checks.append(
                Check("trigger_recency", CheckResult.PASS, f"trigger {freshest} days old")
            )
    else:
        report.checks.append(
            Check("trigger_recency", CheckResult.PASS, "no trigger claimed")
        )

    # 6. Do they already have enough recruiters?
    if (
        profile.roles_per_recruiter is not None
        and profile.roles_per_recruiter < segment.capacity_gap_ratio / 2
    ):
        report.checks.append(
            Check(
                "recruiting_capacity",
                CheckResult.REVIEW,
                f"{profile.roles_per_recruiter:.1f} roles per recruiter is well "
                f"inside the {segment.capacity_gap_ratio:.0f} gap threshold",
            )
        )
    elif account.company.recruiting_team_recently_expanded and not profile.aged_count:
        report.checks.append(
            Check(
                "recruiting_capacity",
                CheckResult.REVIEW,
                "TA team recently expanded and no aged roles indicate overflow",
            )
        )
    else:
        report.checks.append(
            Check("recruiting_capacity", CheckResult.PASS, "capacity gap holds up")
        )

    # 7. Is there a better buyer?
    better = _better_buyer_available(committee, segment)
    if better:
        report.checks.append(
            Check("buyer_selection", CheckResult.REVIEW, better)
        )
    else:
        report.checks.append(
            Check(
                "buyer_selection",
                CheckResult.PASS,
                f"{committee.primary.role.value} is the right seat for "
                f"{segment.label}"
                if committee.primary
                else "no buyer",
            )
        )

    # 8. Are several signals really one event?
    if suppressed_events:
        report.checks.append(
            Check(
                "event_deduplication",
                CheckResult.PASS,
                f"{len(suppressed_events)} signal(s) collapsed into shared events: "
                + ", ".join(f"{k} ({e})" for k, e in suppressed_events[:4]),
            )
        )
    else:
        report.checks.append(
            Check("event_deduplication", CheckResult.PASS, "no overlapping events found")
        )

    # 9. Is the engagement still warm?  Only asked in the engagement lane.
    if account.lane is Lane.ENGAGEMENT:
        engaged = [
            s for s in account.signals if s.key in BRAND_ENGAGEMENT_KEYS
        ]
        if not engaged:
            report.checks.append(
                Check(
                    "engagement_present",
                    CheckResult.FAIL,
                    "engagement lane account with no recorded engagement",
                )
            )
        else:
            age = min(s.age_days(as_of) for s in engaged)
            limit = config.lanes.engagement_max_age_days
            if age > limit:
                report.checks.append(
                    Check(
                        "engagement_freshness",
                        CheckResult.REVIEW,
                        f"newest engagement is {age} days old (limit {limit}) — "
                        "a reply this late reads as cold outreach",
                    )
                )
            else:
                report.checks.append(
                    Check(
                        "engagement_freshness",
                        CheckResult.PASS,
                        f"engaged {age} day(s) ago",
                    )
                )

    # Conflicting evidence always goes to a human (rule 8 of section 7).
    if contradictions:
        report.checks.append(
            Check(
                "evidence_conflict",
                CheckResult.REVIEW,
                f"{len(contradictions)} contradicting source(s) — human decides",
            )
        )

    return report


def _better_buyer_available(committee: BuyingCommittee, segment) -> str | None:
    if committee.primary is None:
        return None
    priority = segment.buyer_priority
    if not priority:
        return None
    primary_rank = (
        priority.index(committee.primary.role)
        if committee.primary.role in priority
        else len(priority)
    )
    for person in committee.secondary:
        rank = priority.index(person.role) if person.role in priority else len(priority)
        if rank < primary_rank:
            return (
                f"{person.name} ({person.title}) outranks the selected primary "
                f"{committee.primary.name} for this segment"
            )
    return None


def build_validation_prompt(scored: ScoredAccount) -> str:
    """Prompt for an optional LLM second pass over an already-checked lead."""
    recommendation = {
        "company": scored.account.company.name,
        "domain": scored.account.domain,
        "primary_buyer": scored.committee.primary.name if scored.committee.primary else None,
        "fit": scored.fit.total,
        "intent": scored.intent.total,
        "confidence": scored.confidence.total,
        "why_now": scored.why_now,
    }
    evidence = [
        {"url": e.url, "source": e.source.value, "observed_at": e.observed_at.isoformat()}
        for line in (*scored.fit.all_lines, *scored.intent.all_lines)
        for e in line.evidence
    ]
    return VALIDATION_PROMPT.format(
        recommendation=json.dumps(recommendation, indent=2),
        evidence=json.dumps(evidence[:40], indent=2),
    )


def recheck_date(scored_disposition: Disposition, as_of: date, config: EngineConfig) -> date:
    """Every profile carries the date it must be looked at again."""
    days = {
        Disposition.DELIVER: config.delivery.recheck_days,
        Disposition.REVIEW: 7,
        Disposition.BELOW_THRESHOLD: 30,
        Disposition.REJECT: 90,
    }[scored_disposition]
    return as_of + timedelta(days=days)
