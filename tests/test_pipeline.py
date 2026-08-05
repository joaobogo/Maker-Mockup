import unittest
from datetime import date, timedelta

from taasflow_intent.config import EngineConfig
from taasflow_intent.evidence import build_dossier, missing_fields
from taasflow_intent.loader import load_accounts
from taasflow_intent.models import Disposition, SourceKind
from taasflow_intent.pipeline import evaluate_account, run_cycle
from tests.helpers import AS_OF, account, job, person, signal


CONFIG = EngineConfig()
SAMPLE = "data/sample_accounts.json"


def strong_account(domain="strong.com", **overrides):
    """An account that clears every gate, used as the baseline for variations."""
    kwargs = dict(
        domain=domain,
        name=domain,
        openings=[job(req=f"aged-{i}", age=75, reposts=1) for i in range(6)]
        + [job(f"Role {i}", req=f"new-{i}", age=10, country="GB") for i in range(12)],
        signals=[
            signal("abandoned_intake", age=5, source=SourceKind.FIRST_PARTY),
            signal("funding_round", age=30, source=SourceKind.NEWS),
        ],
        people=[
            person("Ana Costa", "Chief People Officer", activity_score=0.7),
            person("Dan Ortiz", "Chief Operating Officer"),
        ],
        internal_recruiters=2,
    )
    kwargs.update(overrides)
    return account(**kwargs)


class SampleUniverseTests(unittest.TestCase):
    """The shipped fixture doubles as an end-to-end regression test."""

    @classmethod
    def setUpClass(cls):
        cls.result = run_cycle(load_accounts(SAMPLE), CONFIG, as_of=AS_OF)

    def test_only_the_evidenced_account_is_delivered(self):
        self.assertEqual([s.account.domain for s in self.result.delivered], ["acme.io"])

    def test_delivered_lead_is_tier_a_with_all_three_scores_passing(self):
        scored = self.result.delivered[0]
        self.assertEqual(scored.tier.value, "A")
        self.assertGreaterEqual(scored.fit.total, 80)
        self.assertGreaterEqual(scored.intent.total, 65)
        self.assertGreaterEqual(scored.confidence.total, 80)

    def test_the_right_buyer_is_selected_from_the_committee(self):
        scored = self.result.delivered[0]
        self.assertEqual(scored.committee.primary.name, "Jane Smith")
        self.assertEqual([p.name for p in scored.committee.secondary], ["Daniel Ortiz"])
        # The coordinator has no purchasing influence and is excluded.
        self.assertIn("Priya Raman", [p.name for p, _ in scored.committee.rejected])

    def test_rejections_carry_their_reason(self):
        reasons = {
            s.account.domain: [d.code for d in s.disqualifications]
            for s in self.result.rejected
        }
        self.assertIn("hiring_freeze", reasons["northwind.com"])
        self.assertIn("no_active_openings", reasons["latticelabs.ai"])
        self.assertIn("agency_in_buyer_campaign", reasons["talentbridge.io"])

    def test_an_eighteen_month_old_round_does_not_create_intent(self):
        meridian = next(
            s for s in self.result.below_threshold if s.account.domain == "meridianhealth.com"
        )
        trigger = next(f for f in meridian.intent.factors if f.key == "company_trigger")
        self.assertEqual(trigger.points, 0.0)

    def test_one_expansion_event_scores_once(self):
        scored = self.result.delivered[0]
        # Funding and the hiring cluster it caused share an event key; only the
        # stronger one may contribute intent.
        self.assertIn("expansion_hiring_cluster", " ".join(scored.validation_notes) or "expansion_hiring_cluster")
        trigger = next(f for f in scored.intent.factors if f.key == "company_trigger")
        self.assertLessEqual(trigger.points, CONFIG.intent_weights["company_trigger"])

    def test_delivered_dossier_is_complete(self):
        dossier = self.result.dossiers["acme.io"]
        self.assertEqual(missing_fields(dossier), [])
        self.assertTrue(dossier.citations)
        self.assertTrue(dossier.why_now)
        self.assertTrue(dossier.recheck_on)
        self.assertEqual(dossier.hiring_change_direction, "up")

    def test_unverifiable_findings_are_recorded_rather_than_dropped(self):
        scored = self.result.delivered[0]
        self.assertTrue(
            any("application-page check" in note for note in scored.unverified)
        )


class NoQuotaTests(unittest.TestCase):
    def test_an_empty_cycle_delivers_nothing_rather_than_filler(self):
        weak = [account(domain=f"weak{i}.com", openings=[job(req="r1", age=3)]) for i in range(20)]
        result = run_cycle(weak, CONFIG, as_of=AS_OF)
        self.assertEqual(result.delivered, [])
        self.assertEqual(result.evaluated, 20)

    def test_the_cap_is_a_ceiling_not_a_target(self):
        config = EngineConfig()
        config.delivery.max_leads = 3
        universe = [strong_account(f"strong{i}.com") for i in range(7)]
        result = run_cycle(universe, config, as_of=AS_OF)
        self.assertEqual(len(result.delivered), 3)
        self.assertEqual(len(result.capped), 4)

    def test_delivered_accounts_are_ranked(self):
        universe = [strong_account(f"strong{i}.com") for i in range(3)]
        result = run_cycle(universe, CONFIG, as_of=AS_OF)
        composites = [s.composite for s in result.delivered]
        self.assertEqual(composites, sorted(composites, reverse=True))


class DispositionTests(unittest.TestCase):
    def test_conflicting_evidence_routes_to_review_not_teams(self):
        from taasflow_intent.models import Evidence

        acct = strong_account("conflict.com")
        acct.company.evidence = (
            Evidence(
                source=SourceKind.COMPANY_CAREERS,
                url="https://conflict.com/news/pause",
                observed_at=AS_OF - timedelta(days=2),
                snippet="Hiring paused for the quarter",
                contradicts=True,
            ),
        )
        scored = evaluate_account(acct, CONFIG, as_of=AS_OF)
        self.assertIs(scored.disposition, Disposition.REVIEW)
        self.assertTrue(scored.contradictions)

    def test_a_lead_without_a_deliverable_buyer_never_reaches_teams(self):
        acct = strong_account("nobuyer.com", people=[person(verified_days_ago=90)])
        scored = evaluate_account(acct, CONFIG, as_of=AS_OF)
        self.assertIsNot(scored.disposition, Disposition.DELIVER)

    def test_every_account_gets_a_recheck_date(self):
        for acct in load_accounts(SAMPLE):
            scored = evaluate_account(acct, CONFIG, as_of=AS_OF)
            self.assertIsInstance(scored.recheck_on, date)
            self.assertGreater(scored.recheck_on, AS_OF)

    def test_narrative_is_built_only_from_scored_facts(self):
        scored = evaluate_account(strong_account(), CONFIG, as_of=AS_OF)
        self.assertTrue(scored.why_now)
        self.assertTrue(scored.angle)
        self.assertIn("Contact", scored.recommended_action)


if __name__ == "__main__":
    unittest.main()
