import unittest
from datetime import timedelta

from taasflow_intent.committee import build_committee
from taasflow_intent.config import EngineConfig
from taasflow_intent.hiring import build_profile
from taasflow_intent.models import ApplyStatus, Disposition
from taasflow_intent.validation import (
    CheckResult,
    ResearchOutput,
    build_validation_prompt,
    check_research_output,
    recheck_date,
    validate,
)
from taasflow_intent.pipeline import evaluate_account
from tests.helpers import AS_OF, account, ago, job, person, signal
from tests.test_pipeline import strong_account


CONFIG = EngineConfig()


def report_for(acct, **kwargs):
    profile = build_profile(
        acct.openings,
        as_of=AS_OF,
        caps=CONFIG.capabilities,
        recruiters=acct.company.internal_recruiters,
    )
    committee = build_committee(
        acct.people,
        segment=CONFIG.segment(acct.segment),
        as_of=AS_OF,
        policy=CONFIG.signal_policy,
    )
    return validate(acct, profile, committee, CONFIG, as_of=AS_OF, **kwargs)


def check(report, name):
    return next(c for c in report.checks if c.name == name)


class ResearchContractTests(unittest.TestCase):
    """Stage 1 may not conclude anything without URLs and dates."""

    def test_a_claim_without_a_url_is_rejected(self):
        problems = check_research_output(
            ResearchOutput(
                domain="acme.io",
                claims=[{"statement": "18 open roles", "observed_at": "2026-08-01"}],
            )
        )
        self.assertTrue(any("no source URL" in p for p in problems))

    def test_a_claim_without_a_date_is_rejected(self):
        problems = check_research_output(
            ResearchOutput(
                domain="acme.io",
                claims=[{"statement": "18 open roles", "url": "https://acme.io/careers"}],
            )
        )
        self.assertTrue(any("no observation date" in p for p in problems))

    def test_a_malformed_date_is_rejected(self):
        problems = check_research_output(
            ResearchOutput(
                domain="acme.io",
                claims=[
                    {
                        "statement": "18 open roles",
                        "url": "https://acme.io/careers",
                        "observed_at": "last week",
                    }
                ],
            )
        )
        self.assertTrue(any("is not a date" in p for p in problems))

    def test_output_with_no_claims_is_rejected(self):
        self.assertTrue(check_research_output(ResearchOutput(domain="acme.io", claims=[])))

    def test_a_fully_cited_claim_passes(self):
        self.assertEqual(
            check_research_output(
                ResearchOutput(
                    domain="acme.io",
                    claims=[
                        {
                            "statement": "18 open roles",
                            "url": "https://acme.io/careers",
                            "observed_at": "2026-08-01",
                        }
                    ],
                    unverified=["headcount of the TA team"],
                )
            ),
            [],
        )


class AdversarialCheckTests(unittest.TestCase):
    """Stage 2 tries to disprove the recommendation."""

    def test_no_verified_roles_fails_outright(self):
        report = report_for(account(openings=[]))
        self.assertIs(check(report, "jobs_still_active").result, CheckResult.FAIL)
        self.assertIs(report.disposition, Disposition.REJECT)

    def test_mostly_unchecked_postings_go_to_review(self):
        openings = [job(req="ok", age=20)]
        openings += [
            job(req=f"u{i}", age=20, apply_status=ApplyStatus.UNCHECKED) for i in range(5)
        ]
        report = report_for(account(openings=openings))
        self.assertIs(check(report, "jobs_still_active").result, CheckResult.REVIEW)

    def test_a_departed_buyer_fails_the_recommendation(self):
        report = report_for(account(people=[person(has_left_company=True)]))
        self.assertIs(check(report, "person_employment").result, CheckResult.FAIL)

    def test_an_advisory_title_is_flagged(self):
        report = report_for(
            account(people=[person("Ana Costa", "Fractional Chief People Officer")])
        )
        self.assertIs(check(report, "advisory_role").result, CheckResult.REVIEW)

    def test_an_old_funding_round_is_flagged_as_context(self):
        report = report_for(account(signals=[signal("funding_round", age=540)]))
        self.assertIs(check(report, "trigger_recency").result, CheckResult.REVIEW)

    def test_ample_recruiting_capacity_is_flagged(self):
        report = report_for(
            account(openings=[job(req=f"r{i}", age=20) for i in range(4)], internal_recruiters=10)
        )
        self.assertIs(check(report, "recruiting_capacity").result, CheckResult.REVIEW)

    def test_a_better_buyer_in_the_committee_is_flagged(self):
        # In mid-market the TA lead outranks People, so a People primary with a
        # TA lead sitting in the committee should be questioned.
        from taasflow_intent.models import BuyingCommittee

        committee = BuyingCommittee(
            primary=person("Ana Costa", "Chief People Officer"),
            secondary=[person("Jane Smith", "VP Talent Acquisition")],
        )
        from taasflow_intent.committee import with_classified_role

        committee.primary = with_classified_role(committee.primary)
        committee.secondary = [with_classified_role(p) for p in committee.secondary]

        acct = account(segment="mid_market", employee_count=1200, stage="private")
        profile = build_profile(acct.openings, as_of=AS_OF, caps=CONFIG.capabilities)
        report = validate(acct, profile, committee, CONFIG, as_of=AS_OF)
        self.assertIs(check(report, "buyer_selection").result, CheckResult.REVIEW)

    def test_grouped_events_are_reported(self):
        report = report_for(
            account(), suppressed_events=[("expansion_hiring_cluster", "round-c")]
        )
        self.assertIn("collapsed", check(report, "event_deduplication").detail)

    def test_a_clean_account_survives_every_check(self):
        report = report_for(strong_account())
        self.assertEqual(report.failed, [])
        self.assertEqual(report.needs_review, [])
        self.assertIs(report.disposition, Disposition.DELIVER)


class RecheckTests(unittest.TestCase):
    def test_every_disposition_gets_a_recheck_horizon(self):
        for disposition in Disposition:
            self.assertGreater(recheck_date(disposition, AS_OF, CONFIG), AS_OF)

    def test_review_is_looked_at_sooner_than_a_rejection(self):
        self.assertLess(
            recheck_date(Disposition.REVIEW, AS_OF, CONFIG),
            recheck_date(Disposition.REJECT, AS_OF, CONFIG),
        )


class PromptTests(unittest.TestCase):
    def test_the_validation_prompt_carries_the_claim_and_its_evidence(self):
        scored = evaluate_account(strong_account(), CONFIG, as_of=AS_OF)
        prompt = build_validation_prompt(scored)
        self.assertIn("DISPROVE", prompt)
        self.assertIn("strong.com", prompt)
        self.assertIn("observed_at", prompt)


if __name__ == "__main__":
    unittest.main()
