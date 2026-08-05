import unittest

from taasflow_intent import scoring
from taasflow_intent.committee import build_committee
from taasflow_intent.config import (
    CONFIDENCE_WEIGHTS,
    FIT_WEIGHTS,
    INTENT_WEIGHTS,
    EngineConfig,
)
from taasflow_intent.hiring import build_profile
from taasflow_intent.models import Evidence, SourceKind
from taasflow_intent.scoring import (
    passes_thresholds,
    saturate,
    score_confidence,
    score_fit,
    score_intent,
    tier_for,
)
from taasflow_intent.signals import group_events, partition_signals
from tests.helpers import AS_OF, account, ago, evidence, job, person, signal


CONFIG = EngineConfig()


def score(acct):
    signal_set = partition_signals(acct.signals, AS_OF)
    events = group_events(signal_set.live)
    profile = build_profile(
        acct.openings,
        as_of=AS_OF,
        caps=CONFIG.capabilities,
        recruiters=acct.company.internal_recruiters,
    )
    segment = CONFIG.segment(acct.segment)
    committee = build_committee(
        acct.people, segment=segment, as_of=AS_OF, policy=CONFIG.signal_policy
    )
    fit = score_fit(acct, profile, committee, CONFIG)
    intent = score_intent(acct, profile, signal_set, events, CONFIG, as_of=AS_OF)
    confidence = score_confidence(
        acct, profile, signal_set, events, committee, CONFIG, as_of=AS_OF
    )
    return fit, intent, confidence


class WeightTests(unittest.TestCase):
    def test_each_score_is_out_of_one_hundred(self):
        for weights in (FIT_WEIGHTS, INTENT_WEIGHTS, CONFIDENCE_WEIGHTS):
            self.assertEqual(sum(weights.values()), 100)

    def test_factor_points_never_exceed_their_weight(self):
        fit, intent, confidence = score(
            account(
                openings=[job(req=f"r{i}", age=80, reposts=1) for i in range(30)],
                signals=[
                    signal(key, age=1, source=SourceKind.FIRST_PARTY)
                    for key in ("abandoned_intake", "requested_info", "referral")
                ],
            )
        )
        for card, weights in (
            (fit, FIT_WEIGHTS),
            (intent, INTENT_WEIGHTS),
            (confidence, CONFIDENCE_WEIGHTS),
        ):
            for factor in card.factors:
                self.assertLessEqual(
                    factor.points, weights[factor.key] + 1e-9, factor.key
                )

    def test_saturation_stops_many_weak_signals_beating_one_strong_one(self):
        self.assertLess(saturate([0.2] * 5), saturate([0.95]))


class SeparationTests(unittest.TestCase):
    """The point of three scores: neither number can hide behind the other."""

    def test_perfect_fit_with_no_current_need_fails_on_intent_alone(self):
        quiet = account(
            openings=[job(req="r1", age=20), job(req="r2", age=15)],
            internal_recruiters=8,
        )
        fit, intent, confidence = score(quiet)
        self.assertLess(intent.total, CONFIG.thresholds.intent)
        passed, failures = passes_thresholds(
            fit.total, intent.total, confidence.total, CONFIG.segment("series_a_c")
        )
        self.assertFalse(passed)
        self.assertTrue(any("intent" in f for f in failures))

    def test_busy_hiring_outside_the_segment_fails_on_fit(self):
        too_big = account(
            employee_count=40_000,
            openings=[job(req=f"r{i}", age=60) for i in range(25)],
        )
        fit, intent, _ = score(too_big)
        self.assertGreater(intent.total, 40)
        self.assertLess(fit.total, CONFIG.thresholds.fit)


class NegativeEvidenceTests(unittest.TestCase):
    def test_contradictory_evidence_lowers_intent_and_confidence(self):
        contradiction = Evidence(
            source=SourceKind.COMPANY_CAREERS,
            url="https://example.com/careers/notice",
            observed_at=ago(2),
            snippet="We have paused external hiring",
            contradicts=True,
        )
        base = account(openings=[job(req=f"r{i}", age=60) for i in range(12)])
        flagged = account(openings=[job(req=f"r{i}", age=60) for i in range(12)])
        flagged.company.evidence = (contradiction,)

        _, base_intent, base_conf = score(base)
        _, flagged_intent, flagged_conf = score(flagged)

        self.assertLess(flagged_intent.total, base_intent.total)
        self.assertLess(flagged_conf.total, base_conf.total)

    def test_a_pile_of_weak_positives_cannot_bury_a_hiring_freeze(self):
        noisy = account(
            openings=[job(req=f"r{i}", age=60) for i in range(20)],
            signals=[
                signal(key, age=3)
                for key in (
                    "ats_detected",
                    "fragmented_tooling",
                    "careers_page_inconsistencies",
                    "manager_led_recruiting",
                    "agency_usage",
                )
            ],
            hiring_freeze=True,
        )
        _, intent, _ = score(noisy)
        self.assertLess(intent.total, CONFIG.thresholds.intent)

    def test_unverified_postings_cost_intent_points(self):
        from taasflow_intent.models import ApplyStatus

        openings = [job(req=f"r{i}", age=60) for i in range(10)]
        openings += [
            job(req=f"u{i}", age=20, apply_status=ApplyStatus.UNCHECKED) for i in range(4)
        ]
        _, intent, _ = score(account(openings=openings))
        penalties = {p.key for p in intent.penalties}
        self.assertIn("unverified_openings", penalties)


class FirstPartyDominanceTests(unittest.TestCase):
    def test_first_party_activity_outweighs_inferred_person_activity(self):
        first_party = account(
            openings=[job(req=f"r{i}", age=40) for i in range(6)],
            signals=[signal("abandoned_intake", age=3, source=SourceKind.FIRST_PARTY)],
        )
        linkedin_only = account(
            openings=[job(req=f"r{i}", age=40) for i in range(6)],
            signals=[
                signal("buyer_posted_hiring_pain", age=3, source=SourceKind.LINKEDIN)
            ],
        )
        _, fp_intent, _ = score(first_party)
        _, li_intent, _ = score(linkedin_only)
        self.assertGreater(fp_intent.total, li_intent.total)

    def test_net_new_accounts_can_still_qualify_without_first_party_activity(self):
        net_new = account(
            openings=[job(req=f"r{i}", age=70, reposts=1) for i in range(6)]
            + [job(req=f"n{i}", age=10) for i in range(12)],
            signals=[signal("funding_round", age=20, source=SourceKind.NEWS)],
            people=[person(activity_score=0.7), person("Dan Ortiz", "Chief Operating Officer")],
        )
        _, intent, _ = score(net_new)
        self.assertGreaterEqual(intent.total, CONFIG.thresholds.intent)


class LinkedInProfileTests(unittest.TestCase):
    """The LinkedIn-first profile changes the weights, not the guardrails."""

    def setUp(self):
        self.config = EngineConfig.for_profile("linkedin_first")

    def _score(self, acct):
        signal_set = partition_signals(acct.signals, AS_OF)
        events = group_events(signal_set.live)
        profile = build_profile(
            acct.openings,
            as_of=AS_OF,
            caps=self.config.capabilities,
            recruiters=acct.company.internal_recruiters,
        )
        committee = build_committee(
            acct.people,
            segment=self.config.segment(acct.segment),
            as_of=AS_OF,
            policy=self.config.signal_policy,
        )
        return scoring.score_intent(
            acct,
            profile,
            signal_set,
            events,
            self.config,
            as_of=AS_OF,
            committee=committee,
        )

    def test_the_profile_still_totals_one_hundred(self):
        self.assertEqual(sum(self.config.intent_weights.values()), 100)

    def test_reachability_is_scored_only_by_this_profile(self):
        acct = account(openings=[job(req=f"r{i}", age=40) for i in range(6)])
        keys = {f.key for f in self._score(acct).factors}
        self.assertIn("buyer_reachability", keys)

        default = EngineConfig()
        signal_set = partition_signals(acct.signals, AS_OF)
        card = scoring.score_intent(
            acct,
            build_profile(acct.openings, as_of=AS_OF, caps=default.capabilities),
            signal_set,
            group_events(signal_set.live),
            default,
            as_of=AS_OF,
        )
        self.assertNotIn("buyer_reachability", {f.key for f in card.factors})

    def test_a_warm_active_buyer_outscores_an_unreachable_one(self):
        from taasflow_intent.models import LinkedInPresence

        openings = [job(req=f"r{i}", age=40) for i in range(6)]
        warm = account(
            openings=openings,
            people=[
                person(
                    "Ana Costa",
                    "Chief People Officer",
                    linkedin=LinkedInPresence(
                        connection_degree=2, mutual_connections=8, last_activity_at=ago(3)
                    ),
                )
            ],
        )
        cold = account(
            openings=openings,
            people=[
                person(
                    "Ana Costa",
                    "Chief People Officer",
                    linkedin=LinkedInPresence(connection_degree=3, last_activity_at=ago(300)),
                )
            ],
        )
        self.assertGreater(self._score(warm).total, self._score(cold).total)

    def test_buyer_posts_matter_more_than_under_the_default_profile(self):
        acct = account(
            openings=[job(req=f"r{i}", age=40) for i in range(6)],
            signals=[
                signal("buyer_posted_hiring_pain", age=3, source=SourceKind.LINKEDIN)
            ],
        )
        linkedin_points = next(
            f for f in self._score(acct).factors if f.key == "buyer_activity"
        ).points
        self.assertGreater(linkedin_points, CONFIG.intent_weights["buyer_activity"])

    def test_linkedin_activity_alone_still_cannot_qualify_an_account(self):
        # Loud buyer, no verified hiring: the guardrail must hold.
        loud = account(
            openings=[],
            signals=[
                signal(key, age=2, source=SourceKind.LINKEDIN)
                for key in (
                    "buyer_posted_hiring_pain",
                    "buyer_shared_urgent_roles",
                    "buyer_discussed_recruiting_cost",
                    "buyer_building_recruiting_function",
                )
            ],
        )
        self.assertLess(self._score(loud).total, self.config.thresholds.intent)

    def test_a_linkedin_post_cannot_certify_that_a_role_is_open(self):
        # LinkedIn is not authoritative for a hiring claim, so a Tier 2 signal
        # sourced only from LinkedIn is discarded rather than scored.
        acct = account(
            openings=[job(req=f"r{i}", age=40) for i in range(6)],
            signals=[signal("verified_openings", age=2, source=SourceKind.LINKEDIN)],
        )
        signal_set = partition_signals(acct.signals, AS_OF)
        self.assertEqual(signal_set.live, [])
        self.assertEqual(len(signal_set.unsupported), 1)


class TieringTests(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(tier_for(90, 90, 92).value, "A")
        self.assertEqual(tier_for(85, 78, 88).value, "B")
        self.assertEqual(tier_for(82, 66, 82).value, "C")


if __name__ == "__main__":
    unittest.main()
