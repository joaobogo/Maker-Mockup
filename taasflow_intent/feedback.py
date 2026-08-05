"""The feedback loop — section 12 of the brief.

Leadership's card clicks and the downstream commercial outcomes are the
training data.  Two things happen here:

* the quality metrics are computed from real events rather than vanity numbers;
* scoring weights are recalibrated from *meetings and opportunities*, not from
  LinkedIn acceptance rates.

Recalibration is intentionally conservative: bounded, damped, and requiring a
minimum sample, because a scoring model that chases fifteen data points is
worse than one that stays still.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any, Iterable


class Outcome(str, Enum):
    """Everything leadership or the CRM can say about a delivered lead."""

    APPROVED = "approved"
    REJECTED = "rejected"
    WRONG_BUYER = "wrong_buyer"  # right company, wrong person
    WRONG_TIMING = "wrong_timing"  # strong fit, weak timing
    WRONG_COMPANY = "wrong_company"
    FALSE_HIRING_SIGNAL = "false_hiring_signal"
    ALREADY_KNOWN = "already_known"  # existing relationship
    CONTACTED = "contacted"
    REPLIED = "replied"
    POSITIVE_REPLY = "positive_reply"
    MEETING_BOOKED = "meeting_booked"
    OPPORTUNITY_CREATED = "opportunity_created"
    CLOSED_CUSTOMER = "closed_customer"


#: Outcomes that say the lead itself was wrong, for the accuracy metrics.
EVIDENCE_FAILURES = {Outcome.FALSE_HIRING_SIGNAL, Outcome.WRONG_COMPANY}
STALE_OR_DUPLICATE = {Outcome.ALREADY_KNOWN}
#: The outcomes recalibration actually optimises for.
COMMERCIAL_SUCCESS = {
    Outcome.MEETING_BOOKED,
    Outcome.OPPORTUNITY_CREATED,
    Outcome.CLOSED_CUSTOMER,
}


@dataclass
class FeedbackEvent:
    domain: str
    outcome: Outcome
    occurred_on: date
    segment: str = ""
    buyer_linkedin_url: str = ""
    #: Snapshot of the three scores at delivery, for recalibration.
    fit: int = 0
    intent: int = 0
    confidence: int = 0
    #: Intent factors that carried the lead, keyed by factor name.
    factor_points: dict[str, float] = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["outcome"] = self.outcome.value
        data["occurred_on"] = self.occurred_on.isoformat()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FeedbackEvent":
        data = dict(data)
        data["outcome"] = Outcome(data["outcome"])
        data["occurred_on"] = date.fromisoformat(data["occurred_on"])
        return cls(**data)


@dataclass
class FeedbackStore:
    """Append-only log of feedback events, persisted as JSON lines."""

    path: Path | None = None
    events: list[FeedbackEvent] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path) -> "FeedbackStore":
        p = Path(path)
        store = cls(path=p)
        if p.exists():
            for line in p.read_text().splitlines():
                line = line.strip()
                if line:
                    store.events.append(FeedbackEvent.from_dict(json.loads(line)))
        return store

    def record(self, event: FeedbackEvent) -> None:
        self.events.append(event)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as handle:
                handle.write(json.dumps(event.to_dict()) + "\n")

    def for_segment(self, segment: str) -> list[FeedbackEvent]:
        return [e for e in self.events if e.segment == segment]


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------


@dataclass
class QualityMetrics:
    delivered: int = 0
    leadership_acceptance_rate: float | None = None
    evidence_accuracy: float | None = None
    correct_decision_maker_rate: float | None = None
    duplicate_or_stale_rate: float | None = None
    positive_reply_rate: float | None = None
    meeting_rate: float | None = None
    lead_to_opportunity_rate: float | None = None

    #: The initial goals from the brief, for reporting against.
    targets = {
        "leadership_acceptance_rate": 0.70,
        "evidence_accuracy": 0.95,
        "correct_decision_maker_rate": 0.85,
        "duplicate_or_stale_rate": 0.03,
    }

    def off_target(self) -> dict[str, tuple[float, float]]:
        """Metrics missing their goal: name -> (actual, target)."""
        out: dict[str, tuple[float, float]] = {}
        for name, target in self.targets.items():
            value = getattr(self, name)
            if value is None:
                continue
            missed = value > target if name == "duplicate_or_stale_rate" else value < target
            if missed:
                out[name] = (value, target)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items()}


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def compute_metrics(events: Iterable[FeedbackEvent]) -> QualityMetrics:
    events = list(events)
    by_domain: dict[str, set[Outcome]] = {}
    for e in events:
        by_domain.setdefault(e.domain, set()).add(e.outcome)

    delivered = len(by_domain)
    metrics = QualityMetrics(delivered=delivered)
    if not delivered:
        return metrics

    decisions = [
        outcomes
        for outcomes in by_domain.values()
        if outcomes
        & {
            Outcome.APPROVED,
            Outcome.REJECTED,
            Outcome.WRONG_BUYER,
            Outcome.WRONG_TIMING,
            Outcome.WRONG_COMPANY,
            Outcome.FALSE_HIRING_SIGNAL,
            Outcome.ALREADY_KNOWN,
        }
    ]
    approved = sum(1 for o in decisions if Outcome.APPROVED in o)
    metrics.leadership_acceptance_rate = _rate(approved, len(decisions))

    evidence_bad = sum(1 for o in by_domain.values() if o & EVIDENCE_FAILURES)
    metrics.evidence_accuracy = _rate(delivered - evidence_bad, delivered)

    # Correct decision-maker rate is only meaningful where the company itself
    # was right — a wrong company says nothing about buyer selection.
    company_right = [
        o
        for o in by_domain.values()
        if not (o & {Outcome.WRONG_COMPANY, Outcome.FALSE_HIRING_SIGNAL})
    ]
    wrong_buyer = sum(1 for o in company_right if Outcome.WRONG_BUYER in o)
    metrics.correct_decision_maker_rate = _rate(
        len(company_right) - wrong_buyer, len(company_right)
    )

    stale = sum(1 for o in by_domain.values() if o & STALE_OR_DUPLICATE)
    metrics.duplicate_or_stale_rate = _rate(stale, delivered)

    contacted = [o for o in by_domain.values() if Outcome.CONTACTED in o]
    positive = sum(1 for o in contacted if Outcome.POSITIVE_REPLY in o)
    metrics.positive_reply_rate = _rate(positive, len(contacted))
    meetings = sum(1 for o in contacted if Outcome.MEETING_BOOKED in o)
    metrics.meeting_rate = _rate(meetings, len(contacted))

    opportunities = sum(
        1 for o in by_domain.values() if Outcome.OPPORTUNITY_CREATED in o
    )
    metrics.lead_to_opportunity_rate = _rate(opportunities, delivered)
    return metrics


def metrics_by_segment(events: Iterable[FeedbackEvent]) -> dict[str, QualityMetrics]:
    buckets: dict[str, list[FeedbackEvent]] = {}
    for e in events:
        buckets.setdefault(e.segment or "unsegmented", []).append(e)
    return {segment: compute_metrics(items) for segment, items in buckets.items()}


# --------------------------------------------------------------------------
# Recalibration
# --------------------------------------------------------------------------

MIN_SAMPLE = 100  # the brief's "after roughly 100 reviewed recommendations"
MAX_WEIGHT_SHIFT = 0.25  # no factor may move more than 25% in one pass


def recalibrate_intent_weights(
    events: Iterable[FeedbackEvent],
    current_weights: dict[str, float],
    *,
    min_sample: int = MIN_SAMPLE,
    damping: float = 0.5,
) -> tuple[dict[str, float], str]:
    """Re-weight intent factors toward the ones that produce real meetings.

    Returns the (possibly unchanged) weights and a human-readable rationale.
    A factor's lift is how much more of its points appear on leads that reached
    a meeting or opportunity than on leads that did not.
    """
    events = list(events)
    outcomes_by_domain: dict[str, set[Outcome]] = {}
    factors_by_domain: dict[str, dict[str, float]] = {}
    for e in events:
        outcomes_by_domain.setdefault(e.domain, set()).add(e.outcome)
        if e.factor_points:
            factors_by_domain.setdefault(e.domain, dict(e.factor_points))

    sample = len(factors_by_domain)
    if sample < min_sample:
        return dict(current_weights), (
            f"not recalibrated: {sample} scored outcomes, need {min_sample}"
        )

    winners = {
        d: f
        for d, f in factors_by_domain.items()
        if outcomes_by_domain.get(d, set()) & COMMERCIAL_SUCCESS
    }
    losers = {d: f for d, f in factors_by_domain.items() if d not in winners}
    if not winners or not losers:
        return dict(current_weights), (
            "not recalibrated: need both successful and unsuccessful leads"
        )

    def mean(pool: dict[str, dict[str, float]], factor: str) -> float:
        if not pool:
            return 0.0
        return sum(points.get(factor, 0.0) for points in pool.values()) / len(pool)

    lifts: dict[str, float] = {}
    for factor in current_weights:
        win, lose = mean(winners, factor), mean(losers, factor)
        denominator = max(1.0, current_weights[factor])
        lifts[factor] = (win - lose) / denominator

    spread = max(abs(v) for v in lifts.values()) or 1.0
    adjusted: dict[str, float] = {}
    for factor, weight in current_weights.items():
        shift = damping * MAX_WEIGHT_SHIFT * (lifts[factor] / spread)
        adjusted[factor] = max(1.0, weight * (1.0 + shift))

    # Renormalise so the score still means "out of 100".
    total = sum(adjusted.values())
    normalised = {k: round(v * 100.0 / total, 2) for k, v in adjusted.items()}

    biggest = max(lifts, key=lambda k: lifts[k])
    smallest = min(lifts, key=lambda k: lifts[k])
    rationale = (
        f"recalibrated on {sample} scored outcomes ({len(winners)} reached a "
        f"meeting or opportunity): '{biggest}' raised, '{smallest}' lowered"
    )
    return normalised, rationale
