"""The three scores: ICP Fit, Current Intent and Evidence Confidence.

They are deliberately kept apart.  A single blended number hides the difference
between "perfect company, no current need" and "hiring hard, but not our
market" — and both of those look like 87/100 once you average them.

Every factor returns a :class:`FactorScore` carrying its own explanation and
the evidence behind it, so the Teams card can show why a number is what it is.
"""

from __future__ import annotations

from datetime import date

from taasflow_intent.committee import authority_score
from taasflow_intent.config import EngineConfig, SegmentConfig
from taasflow_intent.hiring import HiringProfile
from taasflow_intent.models import (
    AUTHORITATIVE_SOURCES,
    Account,
    BuyingCommittee,
    Evidence,
    FactorScore,
    IntentTier,
    JobOpening,
    ScoreCard,
    Signal,
)
from taasflow_intent.signals import (
    SIGNAL_REGISTRY,
    EventMap,
    SignalSet,
    collect_evidence,
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def saturate(values: list[float]) -> float:
    """Combine independent 0..1 strengths without letting them run away.

    Three medium signals should beat one, but ten weak ones must not beat a
    single strong one by sheer count.  ``1 - Π(1 - v)`` gives that shape.
    """
    product = 1.0
    for v in values:
        product *= 1.0 - clamp01(v)
    return 1.0 - product


def recency_weight(age_days: int, ttl_days: int) -> float:
    """1.0 when fresh, decaying to 0.35 at the moment the signal expires."""
    if ttl_days <= 0:
        return 0.0
    remaining = clamp01(1.0 - (max(0, age_days) / ttl_days))
    return 0.35 + 0.65 * remaining


def job_evidence(jobs: list[JobOpening], limit: int = 5) -> tuple[Evidence, ...]:
    return tuple(
        Evidence(
            source=j.source,
            url=j.url,
            observed_at=j.last_seen,
            snippet=j.title,
        )
        for j in jobs[:limit]
    )


def _scorable(signals: list[Signal], events: EventMap) -> list[Signal]:
    """Drop signals suppressed because a sibling already scored their event."""
    return [s for s in signals if events.is_scorable(s)]


def _strength(signal: Signal, as_of: date) -> float:
    definition = SIGNAL_REGISTRY[signal.key]
    base = definition.strength if signal.magnitude is None else clamp01(signal.magnitude)
    return clamp01(base * recency_weight(signal.age_days(as_of), definition.ttl_days))


# --------------------------------------------------------------------------
# ICP Fit
# --------------------------------------------------------------------------


def score_fit(
    account: Account,
    profile: HiringProfile,
    committee: BuyingCommittee,
    config: EngineConfig,
) -> ScoreCard:
    company = account.company
    segment = config.segment(account.segment)
    w = config.fit_weights
    card = ScoreCard(name="ICP Fit")

    # -- company size and stage -------------------------------------------
    size = company.employee_count
    # An unknown stage is not a wrong stage.  Treating them the same way
    # penalises an account twice for one gap in our data — once through the
    # reduced unknown-size score, again through this multiplier — and Apollo
    # returns no funding stage for most private companies.
    stage_known = bool(company.stage)
    stage_ok = (
        (not segment.stages) or (not stage_known) or (company.stage in segment.stages)
    )
    if size is None:
        size_fraction, size_detail = 0.4, "employee count unknown"
    elif (segment.min_employees is not None and size < segment.min_employees) or (
        segment.max_employees is not None and size > segment.max_employees
    ):
        size_fraction, size_detail = 0.0, f"{size} employees outside {segment.label} band"
    else:
        size_fraction, size_detail = 1.0, f"{size} employees fits {segment.label}"
    if not stage_ok:
        size_fraction *= 0.5
        size_detail += f"; stage {company.stage} not in segment"
    elif not stage_known:
        size_detail += "; stage unknown"
    if size is not None and size_fraction == 0.0:
        # Being outside the band is disqualifying information, not merely a
        # missing 15 points — without this the remaining factors can still add
        # up to a passing "fit" for a company in the wrong segment entirely.
        card.penalties.append(
            FactorScore(
                "outside_segment_band",
                "Outside segment size band",
                -25.0,
                0.0,
                f"{size} employees does not belong in {segment.label}; "
                "re-segment before scoring",
            )
        )
    card.factors.append(
        FactorScore(
            "company_stage",
            "Company size / stage",
            round(w["company_stage"] * size_fraction, 1),
            w["company_stage"],
            size_detail,
            company.evidence,
        )
    )

    # -- geography ---------------------------------------------------------
    supported = {c.upper() for c in config.capabilities.supported_countries}
    hiring_countries = set(profile.countries) or {c.upper() for c in company.countries}
    if hiring_countries:
        covered = hiring_countries & supported
        geo_fraction = len(covered) / len(hiring_countries)
        geo_detail = (
            f"{len(covered)}/{len(hiring_countries)} hiring countries supported"
            + (f"; unsupported: {', '.join(sorted(hiring_countries - supported))}"
               if hiring_countries - supported else "")
        )
    else:
        geo_fraction, geo_detail = 0.5, "no hiring location data"
    card.factors.append(
        FactorScore(
            "geography",
            "Geography",
            round(w["geography"] * geo_fraction, 1),
            w["geography"],
            geo_detail,
        )
    )

    # -- industry / business model ----------------------------------------
    if not segment.industries:
        industry_fraction = 1.0 if company.industry else 0.7
        industry_detail = company.industry or "industry unknown; segment is industry-agnostic"
    elif company.industry in segment.industries:
        industry_fraction, industry_detail = 1.0, f"{company.industry} is a target industry"
    else:
        industry_fraction = 0.2
        industry_detail = f"{company.industry or 'unknown'} outside segment target industries"
    card.factors.append(
        FactorScore(
            "industry",
            "Target industry / model",
            round(w["industry"] * industry_fraction, 1),
            w["industry"],
            industry_detail,
        )
    )

    # -- hiring model ------------------------------------------------------
    # "Appropriate for TaaSFlow" means enough concurrent roles to be worth a
    # subscription, and a way of hiring that leaves room for us.
    volume = clamp01(profile.relevant_count / max(1, segment.min_relevant_openings))
    model_parts = [volume]
    model_notes = [f"{profile.relevant_count} relevant roles vs segment floor of {segment.min_relevant_openings}"]
    if company.uses_agencies:
        model_parts.append(0.4)
        model_notes.append("agency spend already in the model")
    if profile.roles_per_recruiter and profile.roles_per_recruiter >= segment.capacity_gap_ratio:
        model_parts.append(0.5)
        model_notes.append(f"{profile.roles_per_recruiter:.1f} roles per recruiter")
    if len(profile.departments) >= 3:
        model_parts.append(0.3)
        model_notes.append(f"{len(profile.departments)} departments hiring")
    model_fraction = saturate(model_parts)
    card.factors.append(
        FactorScore(
            "hiring_model",
            "Hiring model fit",
            round(w["hiring_model"] * model_fraction, 1),
            w["hiring_model"],
            "; ".join(model_notes),
            job_evidence(profile.relevant, 3),
        )
    )

    # -- roles we can actually fill ---------------------------------------
    if profile.active_count:
        coverage = profile.relevant_count / profile.active_count
        coverage_detail = (
            f"{profile.relevant_count}/{profile.active_count} active roles are in "
            "deliverable role families"
        )
    else:
        coverage, coverage_detail = 0.0, "no verified active roles"
    card.factors.append(
        FactorScore(
            "role_coverage",
            "Roles TaaSFlow can fill",
            round(w["role_coverage"] * coverage, 1),
            w["role_coverage"],
            coverage_detail,
        )
    )

    # -- expected commercial value ----------------------------------------
    if not profile.measured:
        # No role volume observed: unknown, not zero.  Scoring it as zero would
        # punish an account for research we have not done yet.
        value_fraction = 0.5
        value_detail = "no role volume observed yet — commercial value unknown"
    elif segment.min_acv and segment.expected_acv:
        # Scale the segment's expected ACV by how much of its reference role
        # volume this account actually has.
        volume_ratio = clamp01(profile.relevant_count / max(1, segment.min_relevant_openings))
        estimated = segment.expected_acv * (0.4 + 0.6 * volume_ratio)
        value_fraction = clamp01(estimated / segment.expected_acv) if estimated >= segment.min_acv else 0.25
        value_detail = f"estimated ACV ~{estimated:,.0f} against a {segment.min_acv:,} floor"
    else:
        value_fraction, value_detail = 0.5, "no commercial model configured for segment"
    card.factors.append(
        FactorScore(
            "commercial_value",
            "Expected commercial value",
            round(w["commercial_value"] * value_fraction, 1),
            w["commercial_value"],
            value_detail,
        )
    )

    # Without any hiring data these two factors cannot be earned, so they
    # leave the denominator rather than silently scoring zero — the same rule
    # applied to first-party activity for net-new accounts.
    if not profile.measured:
        card.available_points = 100.0 - w["hiring_model"] - w["role_coverage"]
        card.availability_note = (
            "no hiring data pulled for this account yet, so hiring-model fit "
            "and role coverage could not be assessed"
        )

    # -- buyer authority ---------------------------------------------------
    authority = authority_score(committee, segment)
    if committee.primary:
        authority_detail = f"{committee.primary.title} — {committee.primary.role.value}"
    else:
        authority_detail = "no verified buyer with purchasing influence"
    card.factors.append(
        FactorScore(
            "buyer_authority",
            "Buyer authority / relevance",
            round(w["buyer_authority"] * authority, 1),
            w["buyer_authority"],
            authority_detail,
            committee.primary.evidence if committee.primary else (),
        )
    )

    if not profile.measured:
        card.factors = [
            f for f in card.factors if f.key not in ("hiring_model", "role_coverage")
        ]
    return card


# --------------------------------------------------------------------------
# Current Intent
# --------------------------------------------------------------------------


def score_intent(
    account: Account,
    profile: HiringProfile,
    signal_set: SignalSet,
    events: EventMap,
    config: EngineConfig,
    *,
    as_of: date,
    committee: BuyingCommittee | None = None,
) -> ScoreCard:
    segment = config.segment(account.segment)
    w = config.intent_weights
    card = ScoreCard(name="Current Intent")

    # -- first-party TaaSFlow activity ------------------------------------
    # Not required — most good prospects are net new — but when present it
    # dominates, which is exactly what the 25-point weight is for.
    first_party = _scorable(signal_set.by_factor("first_party"), events)
    fp_fraction = saturate([_strength(s, as_of) for s in first_party])
    if first_party:
        fp_detail = ", ".join(SIGNAL_REGISTRY[s.key].label for s in first_party)
    else:
        # Net-new accounts have nothing to earn here, so the score is expressed
        # out of the remaining points rather than penalising them for never
        # having visited the site.  When first-party activity *is* present it
        # still dominates: it is the single largest factor available.
        fp_detail = "no first-party activity (net-new account)"
        card.available_points = 100.0 - w.get("first_party", 0.0)
        card.availability_note = (
            "no first-party TaaSFlow activity exists for this account"
        )
    card.factors.append(
        FactorScore(
            "first_party",
            "First-party TaaSFlow activity",
            round(w.get("first_party", 0.0) * fp_fraction, 1),
            w.get("first_party", 0.0),
            fp_detail,
            tuple(collect_evidence(first_party)),
        )
    )

    # -- verified active openings -----------------------------------------
    volume = clamp01(profile.relevant_count / max(1, segment.min_relevant_openings))
    spread = 0.0
    spread_notes = []
    if len(profile.departments) >= 3:
        spread = max(spread, 0.6)
        spread_notes.append(f"{len(profile.departments)} departments")
    if len(profile.countries) >= 2:
        spread = max(spread, 0.8)
        spread_notes.append(f"{len(profile.countries)} countries")
    openings_fraction = 0.8 * volume + 0.2 * spread
    openings_detail = f"{profile.relevant_count} verified relevant openings"
    if spread_notes:
        openings_detail += " across " + " and ".join(spread_notes)
    card.factors.append(
        FactorScore(
            "verified_openings",
            "Verified active openings",
            round(w.get("verified_openings", 0.0) * openings_fraction, 1),
            w.get("verified_openings", 0.0),
            openings_detail,
            job_evidence(profile.relevant),
        )
    )

    # -- hiring acceleration ----------------------------------------------
    if profile.change_pct is not None:
        accel_fraction = clamp01(profile.change_pct / 50.0)
        accel_detail = (
            f"{profile.relevant_count} openings now vs {profile.baseline_30d_ago} "
            f"30 days ago ({profile.change_pct:+.0f}%)"
        )
    elif profile.added_last_30d:
        accel_fraction = clamp01(profile.added_last_30d / 5.0) * 0.8
        accel_detail = (
            f"{profile.added_last_30d} roles added in 30 days; no reliable baseline"
        )
    else:
        accel_fraction, accel_detail = 0.0, "no measurable change in openings"
    card.factors.append(
        FactorScore(
            "hiring_acceleration",
            "Hiring acceleration",
            round(w.get("hiring_acceleration", 0.0) * accel_fraction, 1),
            w.get("hiring_acceleration", 0.0),
            accel_detail,
        )
    )

    # -- aged, repeated or difficult vacancies ----------------------------
    aged_parts: list[float] = []
    aged_notes: list[str] = []
    if profile.relevant_count:
        if profile.aged_count:
            aged_parts.append(clamp01(profile.aged_count / max(3, profile.relevant_count / 2)))
            aged_notes.append(f"{profile.aged_count} roles open 45+ days")
        if profile.long_aged_count:
            aged_parts.append(clamp01(profile.long_aged_count / 3))
            aged_notes.append(f"{profile.long_aged_count} open 90+ days")
        if profile.reposted_count:
            aged_parts.append(clamp01(profile.reposted_count / 3))
            aged_notes.append(f"{profile.reposted_count} reposted")
        if profile.scarce_skill_clusters:
            aged_parts.append(0.6)
            aged_notes.append(
                "scarce skill clusters: " + ", ".join(profile.scarce_skill_clusters)
            )
    aged_fraction = saturate(aged_parts)
    card.factors.append(
        FactorScore(
            "aged_roles",
            "Aged / repeated / difficult roles",
            round(w.get("aged_roles", 0.0) * aged_fraction, 1),
            w.get("aged_roles", 0.0),
            "; ".join(aged_notes) or "no ageing pressure detected",
            job_evidence(
                [j for j in profile.relevant if j.age_days(as_of) >= 45], 3
            ),
        )
    )

    # -- internal recruiting capacity gap ---------------------------------
    capacity_parts: list[float] = []
    capacity_notes: list[str] = []
    if profile.roles_per_recruiter is not None:
        ratio_fraction = clamp01(profile.roles_per_recruiter / segment.capacity_gap_ratio)
        capacity_parts.append(ratio_fraction * 0.9)
        capacity_notes.append(
            f"{profile.relevant_count} roles against "
            f"{profile.recruiters if profile.recruiters is not None else '?'} "
            f"internal recruiters ({profile.roles_per_recruiter:.1f} per recruiter)"
        )
    tech_signals = _scorable(signal_set.by_factor("capacity_gap"), events)
    if tech_signals:
        capacity_parts.append(saturate([_strength(s, as_of) for s in tech_signals]) * 0.5)
        capacity_notes.append(
            ", ".join(SIGNAL_REGISTRY[s.key].label for s in tech_signals)
        )
    capacity_fraction = saturate(capacity_parts)
    card.factors.append(
        FactorScore(
            "capacity_gap",
            "Internal recruiting capacity gap",
            round(w.get("capacity_gap", 0.0) * capacity_fraction, 1),
            w.get("capacity_gap", 0.0),
            "; ".join(capacity_notes) or "recruiting capacity unknown",
            tuple(collect_evidence(tech_signals)),
        )
    )

    # -- recent company trigger -------------------------------------------
    # One event, one primary score: siblings were already suppressed by the
    # event map, so a funding round plus its hiring spike cannot score twice.
    triggers = _scorable(signal_set.by_factor("company_trigger"), events)
    if triggers:
        best = max(triggers, key=lambda s: _strength(s, as_of))
        trigger_fraction = _strength(best, as_of)
        trigger_detail = (
            f"{SIGNAL_REGISTRY[best.key].label} on {best.observed_at.isoformat()}"
            f" ({best.age_days(as_of)} days ago)"
        )
        if len(triggers) > 1:
            trigger_detail += f"; {len(triggers) - 1} further distinct trigger(s)"
        trigger_evidence = tuple(collect_evidence([best]))
    else:
        trigger_fraction, trigger_detail, trigger_evidence = (
            0.0,
            "no trigger inside the freshness window",
            (),
        )
    card.factors.append(
        FactorScore(
            "company_trigger",
            "Recent company trigger",
            round(w.get("company_trigger", 0.0) * trigger_fraction, 1),
            w.get("company_trigger", 0.0),
            trigger_detail,
            trigger_evidence,
        )
    )

    # -- buyer's own activity ---------------------------------------------
    buyer_signals = _scorable(signal_set.by_factor("buyer_activity"), events)
    buyer_fraction = saturate([_strength(s, as_of) for s in buyer_signals])
    card.factors.append(
        FactorScore(
            "buyer_activity",
            "Buyer's relevant activity",
            round(w.get("buyer_activity", 0.0) * buyer_fraction, 1),
            w.get("buyer_activity", 0.0),
            ", ".join(SIGNAL_REGISTRY[s.key].label for s in buyer_signals)
            or "no recent buyer activity",
            tuple(collect_evidence(buyer_signals)),
        )
    )

    # -- buyer reachability -------------------------------------------------
    # Only scored by profiles that weight it (LinkedIn-first).  When LinkedIn
    # is the outreach channel, an unreachable buyer is not a lead: a verified
    # hiring problem you cannot open a conversation about is a research note.
    if w.get("buyer_reachability", 0.0) > 0:
        primary = committee.primary if committee else None
        if primary is not None:
            reach = primary.reachability(as_of)
            presence = primary.linkedin
            bits = []
            if presence.connection_degree:
                bits.append(f"{presence.connection_degree}° connection")
            if presence.mutual_connections:
                bits.append(f"{presence.mutual_connections} mutual")
            days = presence.days_since_activity(as_of)
            if days is not None:
                bits.append(f"active {days}d ago")
            bits.append(f"open with a {presence.best_opening_move}")
            reach_detail = "; ".join(bits)
        else:
            reach, reach_detail = 0.0, "no deliverable buyer to reach"
        card.factors.append(
            FactorScore(
                "buyer_reachability",
                "Buyer reachability on LinkedIn",
                round(w["buyer_reachability"] * reach, 1),
                w["buyer_reachability"],
                reach_detail,
            )
        )

    # -- penalties ---------------------------------------------------------
    # Negative evidence lowers the score directly.  It is never allowed to be
    # outvoted by a pile of weak positives.
    company = account.company
    if company.recruiting_team_recently_expanded:
        card.penalties.append(
            FactorScore(
                "ta_team_expanded",
                "Internal TA team recently expanded",
                -8.0,
                0.0,
                "recent recruiter hires reduce the likelihood of overflow need",
            )
        )
    if company.hiring_freeze:
        card.penalties.append(
            FactorScore("hiring_freeze", "Hiring freeze", -40.0, 0.0, "freeze reported")
        )
    contradictions = [
        e for e in _all_evidence(account, signal_set) if e.contradicts
    ]
    if contradictions:
        card.penalties.append(
            FactorScore(
                "contradictory_evidence",
                "Contradictory evidence",
                -min(20.0, 6.0 * len(contradictions)),
                0.0,
                f"{len(contradictions)} source(s) contradict the hiring conclusion",
                tuple(contradictions),
            )
        )
    if profile.unchecked:
        card.penalties.append(
            FactorScore(
                "unverified_openings",
                "Unverified postings",
                -min(10.0, 2.0 * len(profile.unchecked)),
                0.0,
                f"{len(profile.unchecked)} postings could not be confirmed active",
            )
        )

    # Hiring factors we never measured leave the denominator rather than
    # scoring zero.  A measured zero stays: that one is evidence.
    if not profile.measured:
        unmeasured = (
            "verified_openings",
            "hiring_acceleration",
            "aged_roles",
            "capacity_gap",
        )
        card.available_points -= sum(w.get(k, 0.0) for k in unmeasured)
        card.availability_note = "; ".join(
            part
            for part in (
                card.availability_note,
                "no job data pulled for this account yet — hiring evidence "
                "is absent, not negative",
            )
            if part
        )
        card.factors = [f for f in card.factors if f.key not in unmeasured]

    # A profile that zeroes a factor should not show it on the card at all.
    card.factors = [f for f in card.factors if f.max_points > 0]
    return card


def _all_evidence(account: Account, signal_set: SignalSet) -> list[Evidence]:
    evidence = list(account.company.evidence) + list(account.evidence)
    evidence += collect_evidence(signal_set.live)
    for person in account.people:
        evidence += list(person.evidence)
    return evidence


# --------------------------------------------------------------------------
# Evidence Confidence
# --------------------------------------------------------------------------


def score_confidence(
    account: Account,
    profile: HiringProfile,
    signal_set: SignalSet,
    events: EventMap,
    committee: BuyingCommittee,
    config: EngineConfig,
    *,
    as_of: date,
) -> ScoreCard:
    w = config.confidence_weights
    policy = config.signal_policy
    card = ScoreCard(name="Evidence Confidence")

    evidence = _all_evidence(account, signal_set) + list(job_evidence(profile.relevant, 10))
    citable = [e for e in evidence if e.is_citable]

    # -- source authority --------------------------------------------------
    if citable:
        # Authority is per claim: a LinkedIn post is a direct source for
        # what a buyer said, and not one for whether a role is open.
        authoritative = [e for e in citable if e.is_authoritative]
        authority_fraction = len(authoritative) / len(citable)
        authority_detail = (
            f"{len(authoritative)}/{len(citable)} citations from a source "
            "authoritative for the claim it supports"
        )
    else:
        authority_fraction, authority_detail = 0.0, "no citable evidence"
    card.factors.append(
        FactorScore(
            "source_authority",
            "Source authority",
            round(w["source_authority"] * authority_fraction, 1),
            w["source_authority"],
            authority_detail,
        )
    )

    # -- recency -----------------------------------------------------------
    if citable:
        ages = sorted(e.age_days(as_of) for e in citable)
        median_age = ages[len(ages) // 2]
        recency_fraction = clamp01(1.0 - median_age / max(1, policy.trigger_max_age_days))
        recency_detail = f"median evidence age {median_age} days"
    else:
        recency_fraction, recency_detail = 0.0, "no dated evidence"
    card.factors.append(
        FactorScore(
            "recency",
            "Signal recency",
            round(w["recency"] * recency_fraction, 1),
            w["recency"],
            recency_detail,
        )
    )

    # -- identity match ----------------------------------------------------
    identity_parts: list[str] = []
    identity_fraction = account.company.domain_match_confidence
    identity_parts.append(f"domain match {account.company.domain_match_confidence:.0%}")
    if committee.primary is not None:
        age = committee.primary.employment_age_days(as_of)
        if age is not None and age <= policy.employment_recheck_days:
            identity_parts.append(f"employment verified {age} days ago")
        else:
            identity_fraction *= 0.5
            identity_parts.append("employment verification stale")
    else:
        identity_fraction *= 0.4
        identity_parts.append("no verified buyer")
    if account.company.parent_domain:
        identity_fraction *= 0.8
        identity_parts.append(f"subsidiary of {account.company.parent_domain}")
    card.factors.append(
        FactorScore(
            "identity_match",
            "Identity / company match",
            round(w["identity_match"] * clamp01(identity_fraction), 1),
            w["identity_match"],
            "; ".join(identity_parts),
        )
    )

    # -- corroboration -----------------------------------------------------
    # Extra sources describing the same event raise confidence.  This is the
    # only thing they are allowed to do — intent was already capped.
    corroborating = events.total_corroborating_sources()
    distinct_sources = len({e.source for e in citable})
    corroboration_fraction = clamp01(
        (corroborating * policy.corroboration_bonus + (distinct_sources - 1) * 3.0)
        / max(1.0, policy.max_corroboration_bonus)
    )
    card.factors.append(
        FactorScore(
            "corroboration",
            "Second-source corroboration",
            round(w["corroboration"] * corroboration_fraction, 1),
            w["corroboration"],
            f"{corroborating} corroborating source(s) across grouped events; "
            f"{distinct_sources} distinct source type(s)",
        )
    )

    # -- absence of contradiction -----------------------------------------
    contradictions = [e for e in citable if e.contradicts]
    if contradictions:
        card.factors.append(
            FactorScore(
                "no_contradiction",
                "No contradictory evidence",
                0.0,
                w["no_contradiction"],
                f"{len(contradictions)} contradicting source(s) present",
                tuple(contradictions),
            )
        )
        card.penalties.append(
            FactorScore(
                "contradiction_penalty",
                "Contradiction penalty",
                -min(25.0, 10.0 * len(contradictions)),
                0.0,
                "conflicting evidence caps confidence and routes the lead to review",
                tuple(contradictions),
            )
        )
    else:
        card.factors.append(
            FactorScore(
                "no_contradiction",
                "No contradictory evidence",
                w["no_contradiction"],
                w["no_contradiction"],
                "no source contradicts the conclusion",
            )
        )

    if signal_set.unknown or signal_set.unsupported:
        card.penalties.append(
            FactorScore(
                "unverifiable_signals",
                "Unverifiable signals",
                -min(10.0, 3.0 * (len(signal_set.unknown) + len(signal_set.unsupported))),
                0.0,
                f"{len(signal_set.unknown)} unknown and "
                f"{len(signal_set.unsupported)} unsupported signal(s) discarded",
            )
        )

    return card


# --------------------------------------------------------------------------
# Tiering
# --------------------------------------------------------------------------


def tier_for(fit: int, intent: int, confidence: int) -> IntentTier:
    """Tier is a delivery label, not a gate — the thresholds are the gate."""
    if intent >= 85 and confidence >= 90 and fit >= 85:
        return IntentTier.A
    if intent >= 75 and confidence >= 85:
        return IntentTier.B
    return IntentTier.C


def passes_thresholds(
    fit: int,
    intent: int,
    confidence: int,
    segment: SegmentConfig,
    *,
    thresholds=None,
) -> tuple[bool, list[str]]:
    failures: list[str] = []
    t = thresholds or segment.thresholds
    if fit < t.fit:
        failures.append(f"ICP fit {fit} < {t.fit}")
    if intent < t.intent:
        failures.append(f"intent {intent} < {t.intent}")
    if confidence < t.confidence:
        failures.append(f"confidence {confidence} < {t.confidence}")
    return (not failures), failures
