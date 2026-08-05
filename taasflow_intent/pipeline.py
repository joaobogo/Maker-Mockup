"""End-to-end orchestration for one monitoring cycle.

The order is deliberate and account-first:

    disqualify → verify hiring → build the buying committee → score → validate
    → rank accounts → cap → deliver

Nothing is scored before the hard exclusions have run, and no person is ranked
before their account has qualified.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from taasflow_intent import disqualifiers, scoring, validation
from taasflow_intent.committee import build_committee
from taasflow_intent.config import EngineConfig
from taasflow_intent.evidence import LeadDossier, build_dossier, missing_fields
from taasflow_intent.hiring import build_profile
from taasflow_intent.models import (
    Account,
    Disposition,
    Evidence,
    Lane,
    ScoredAccount,
)
from taasflow_intent.signals import SIGNAL_REGISTRY, group_events, partition_signals
from taasflow_intent.snapshots import SnapshotStore
from taasflow_intent.store import HistoryStore, apply_suppression


@dataclass
class CycleResult:
    """Everything the run produced, including what it chose not to deliver."""

    as_of: date
    delivered: list[ScoredAccount] = field(default_factory=list)
    review: list[ScoredAccount] = field(default_factory=list)
    below_threshold: list[ScoredAccount] = field(default_factory=list)
    rejected: list[ScoredAccount] = field(default_factory=list)
    dossiers: dict[str, LeadDossier] = field(default_factory=dict)
    #: True while the engine is still in its supervised period.
    requires_manual_review: bool = True
    #: Leads that passed but were cut by the delivery cap.
    capped: list[ScoredAccount] = field(default_factory=list)
    #: Leads held back by delivery history: (account, reason).
    suppressed: list[tuple[ScoredAccount, str]] = field(default_factory=list)

    @property
    def evaluated(self) -> int:
        return (
            len(self.delivered)
            + len(self.review)
            + len(self.below_threshold)
            + len(self.rejected)
            + len(self.capped)
            + len(self.suppressed)
        )

    def summary(self) -> str:
        return (
            f"{self.evaluated} accounts evaluated · {len(self.delivered)} delivered · "
            f"{len(self.review)} to review · {len(self.below_threshold)} below "
            f"threshold · {len(self.rejected)} rejected"
            + (f" · {len(self.suppressed)} suppressed" if self.suppressed else "")
            + (f" · {len(self.capped)} held by the cap" if self.capped else "")
        )


def evaluate_account(
    account: Account,
    config: EngineConfig,
    *,
    as_of: date,
    snapshots: "SnapshotStore | None" = None,
) -> ScoredAccount:
    """Score and adjudicate a single account.

    ``snapshots`` supplies the observed 30-day baseline and the coverage note.
    Without it the baseline is reconstructed from postings still live today,
    which undercounts a company that filled roles last month.
    """
    policy = config.signal_policy
    segment = config.segment(account.segment)

    signal_set = partition_signals(account.signals, as_of)
    events = group_events(signal_set.live)

    baseline = (
        snapshots.baseline(account.domain, as_of=as_of) if snapshots else None
    )
    pulled = bool(account.openings) or bool(
        snapshots and snapshots.for_account(account.domain).pulls
    )
    profile = build_profile(
        account.openings,
        as_of=as_of,
        caps=config.capabilities,
        recruiters=account.company.internal_recruiters,
        baseline_override=baseline,
        measured=pulled,
    )

    committee = build_committee(
        account.people,
        segment=segment,
        as_of=as_of,
        policy=policy,
        engaged_urls=account.engaged_person_urls,
    )

    exclusions = disqualifiers.evaluate(account, profile, config, as_of=as_of)

    fit = scoring.score_fit(account, profile, committee, config)
    intent = scoring.score_intent(
        account, profile, signal_set, events, config, as_of=as_of, committee=committee
    )
    confidence = scoring.score_confidence(
        account, profile, signal_set, events, committee, config, as_of=as_of
    )

    coverage_notes: list[str] = []
    if snapshots is not None:
        note = snapshots.for_account(account.domain).coverage_note(as_of=as_of)
        if note:
            coverage_notes.append(note)
    if profile.baseline_source == "inferred" and profile.change_pct is not None:
        coverage_notes.append(
            "hiring change is inferred from live postings, not observed history"
        )

    contradictions = _contradictions(account, signal_set)

    report = validation.validate(
        account,
        profile,
        committee,
        config,
        as_of=as_of,
        suppressed_events=events.suppressed,
        contradictions=contradictions,
    )

    thresholds = config.thresholds_for(account.segment, account.lane.value)
    passed, failures = scoring.passes_thresholds(
        fit.total, intent.total, confidence.total, segment, thresholds=thresholds
    )

    action = disqualifiers.worst_action(exclusions)
    if action == disqualifiers.REJECT:
        disposition = Disposition.REJECT
    elif report.disposition is Disposition.REJECT:
        disposition = Disposition.REJECT
    elif contradictions:
        # Rule 8: conflicting evidence goes to a human, not to Teams and not
        # into the silent "below threshold" pile — someone has to adjudicate it.
        disposition = Disposition.REVIEW
    elif not passed:
        disposition = Disposition.BELOW_THRESHOLD
    elif action == disqualifiers.QUARANTINE or report.disposition is Disposition.REVIEW:
        disposition = Disposition.REVIEW
    else:
        disposition = Disposition.DELIVER

    scored = ScoredAccount(
        account=account,
        fit=fit,
        intent=intent,
        confidence=confidence,
        committee=committee,
        hiring=profile,
        disposition=disposition,
        tier=scoring.tier_for(fit.total, intent.total, confidence.total),
        disqualifications=exclusions,
        contradictions=contradictions,
        unverified=profile.notes() + signal_set.notes() + coverage_notes,
        validation_notes=(
            report.notes()
            + disqualifiers.notes(exclusions)
            + [f"threshold: {f}" for f in failures]
        ),
    )
    scored.recheck_on = validation.recheck_date(disposition, as_of, config)
    _narrate(scored, config, as_of=as_of)

    # A lead that survives everything but cannot fill its dossier is not
    # deliverable — an incomplete record is exactly what section 7 forbids.
    if disposition is Disposition.DELIVER:
        gaps = missing_fields(build_dossier(scored, config, as_of=as_of))
        if gaps:
            scored.disposition = Disposition.REVIEW
            scored.validation_notes.append(
                "dossier incomplete: " + ", ".join(gaps)
            )

    return scored


def _contradictions(account: Account, signal_set) -> list[Evidence]:
    found: list[Evidence] = []
    pools = [account.company.evidence, account.evidence]
    pools += [p.evidence for p in account.people]
    pools += [s.evidence for s in signal_set.live]
    for pool in pools:
        found.extend(e for e in pool if e.contradicts and e.is_citable)
    return found


def _narrate(scored: ScoredAccount, config: EngineConfig, *, as_of: date) -> None:
    """Turn the scored facts into the card's prose, using only scored facts."""
    profile = scored.hiring
    account = scored.account
    segment = config.segment(account.segment)

    why: list[str] = []
    if profile.relevant_count:
        if profile.change_pct is not None and profile.baseline_30d_ago:
            why.append(
                f"{profile.relevant_count} verified openings, up from "
                f"{profile.baseline_30d_ago} last month"
                if profile.change_pct > 0
                else f"{profile.relevant_count} verified openings "
                f"({profile.change_pct:+.0f}% vs last month)"
            )
        else:
            why.append(f"{profile.relevant_count} verified openings")
    if profile.long_aged_count:
        why.append(f"{profile.long_aged_count} roles have been open 90+ days")
    elif profile.aged_count:
        why.append(f"{profile.aged_count} roles have been open 45+ days")
    if profile.reposted_count:
        why.append(f"{profile.reposted_count} roles have been reposted")
    if len(profile.countries) >= 2:
        why.append("Openings span " + ", ".join(profile.countries))
    elif len(profile.departments) >= 3:
        why.append(f"Openings span {len(profile.departments)} departments")
    if profile.scarce_skill_clusters:
        why.append(
            "Several roles compete for the same skill set: "
            + ", ".join(profile.scarce_skill_clusters)
        )

    # First-party and person signals, phrased as observations, not conclusions.
    for line in scored.intent.factors:
        if line.key in ("first_party", "buyer_activity") and line.points > 0:
            who = scored.committee.primary.name if scored.committee.primary else "A buyer"
            prefix = "First-party activity" if line.key == "first_party" else who
            why.append(f"{prefix}: {line.detail}")
        if line.key == "company_trigger" and line.points > 0:
            why.append(line.detail)

    if profile.roles_per_recruiter is not None and profile.recruiters is not None:
        why.append(
            f"Only {profile.recruiters} identifiable internal recruiter(s) support "
            f"approximately {profile.relevant_count} roles"
        )
    scored.why_now = why

    problems: list[str] = []
    if profile.roles_per_recruiter and profile.roles_per_recruiter >= segment.capacity_gap_ratio:
        problems.append("hiring volume is outrunning internal recruiting capacity")
    if len(profile.countries) >= 2:
        problems.append("hiring is spread across countries")
    if profile.aged_count:
        problems.append("hard-to-fill roles are ageing")
    if account.company.uses_agencies:
        problems.append("agency placement fees are already being paid")
    scored.likely_problem = (
        "Likely problem: " + "; ".join(problems) + "."
        if problems
        else "Hiring activity is real but the operating constraint is not yet clear."
    )

    scored.angle = segment.messaging_angle

    primary = scored.committee.primary
    if primary:
        action = f"Contact {primary.name} first"
        if scored.committee.secondary:
            names = ", ".join(
                f"{p.name} ({p.title})" for p in scored.committee.secondary
            )
            action += f"; keep {names} as secondary stakeholder(s)"
        scored.recommended_action = action + "."
    else:
        scored.recommended_action = "No deliverable buyer — identify an owner first."


def run_cycle(
    accounts: list[Account],
    config: EngineConfig,
    *,
    as_of: date,
    history: "HistoryStore | None" = None,
    snapshots: "SnapshotStore | None" = None,
) -> CycleResult:
    """Evaluate a universe of accounts and return the cycle's output.

    There is no minimum.  If nine accounts pass, nine are delivered.
    """
    result = CycleResult(
        as_of=as_of, requires_manual_review=config.delivery.manual_review_all
    )

    for account in accounts:
        scored = evaluate_account(account, config, as_of=as_of, snapshots=snapshots)
        if scored.disposition is Disposition.DELIVER:
            result.delivered.append(scored)
        elif scored.disposition is Disposition.REVIEW:
            result.review.append(scored)
        elif scored.disposition is Disposition.BELOW_THRESHOLD:
            result.below_threshold.append(scored)
        else:
            result.rejected.append(scored)

    # Suppression runs before the cap so a repeat never costs a fresh lead its
    # slot in the queue.
    if history is not None:
        result.delivered, result.suppressed = apply_suppression(
            result.delivered, history, as_of=as_of
        )

    # Rank accounts, then apply the cap.  The cap is a ceiling, never a quota.
    result.delivered.sort(key=lambda s: s.composite, reverse=True)
    cap = config.delivery.max_leads
    if len(result.delivered) > cap:
        result.capped = result.delivered[cap:]
        result.delivered = result.delivered[:cap]

    for scored in result.delivered:
        result.dossiers[scored.account.domain] = build_dossier(
            scored, config, as_of=as_of
        )

    return result
