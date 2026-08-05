import unittest

from taasflow_intent import disqualifiers
from taasflow_intent.config import EngineConfig
from taasflow_intent.hiring import build_profile
from taasflow_intent.models import ApplyStatus, CrmState, SourceKind
from tests.helpers import AS_OF, account, job, person


CONFIG = EngineConfig()


def codes(acct):
    profile = build_profile(
        acct.openings,
        as_of=AS_OF,
        caps=CONFIG.capabilities,
        recruiters=acct.company.internal_recruiters,
    )
    results = disqualifiers.evaluate(acct, profile, CONFIG, as_of=AS_OF)
    return {d.code: d.action for d in results}


class RejectionTests(unittest.TestCase):
    def test_no_verified_vacancies(self):
        self.assertIn("no_active_openings", codes(account(openings=[])))

    def test_hiring_freeze_and_distress(self):
        result = codes(account(hiring_freeze=True, financial_distress=True))
        self.assertEqual(result["hiring_freeze"], disqualifiers.REJECT)
        self.assertEqual(result["financial_distress"], disqualifiers.REJECT)

    def test_single_low_priority_role(self):
        self.assertIn(
            "single_low_priority_role", codes(account(openings=[job(req="r1", age=5)]))
        )

    def test_internship_only(self):
        result = codes(
            account(
                openings=[
                    job("Summer Intern", req="i1", age=10, is_internship=True),
                    job("Winter Intern", req="i2", age=8, is_internship=True),
                ]
            )
        )
        self.assertIn("internship_only", result)

    def test_aggregator_only_postings(self):
        result = codes(
            account(
                openings=[
                    job(req=f"r{i}", age=20, source=SourceKind.AGGREGATOR)
                    for i in range(5)
                ]
            )
        )
        self.assertIn("aggregator_only", result)

    def test_unsupported_geography(self):
        result = codes(
            account(openings=[job(req=f"r{i}", age=20, country="ZZ") for i in range(6)])
        )
        self.assertIn("unsupported_geography", result)

    def test_segment_size_bounds(self):
        self.assertIn("above_segment_size", codes(account(employee_count=9000)))
        self.assertIn("below_segment_size", codes(account(employee_count=4)))

    def test_crm_suppression(self):
        for flag, code in (
            ("do_not_contact", "do_not_contact"),
            ("is_customer", "existing_customer"),
            ("has_open_opportunity", "open_opportunity"),
            ("known_poor_fit", "known_poor_fit"),
        ):
            acct = account(crm=CrmState(**{flag: True}))
            self.assertIn(code, codes(acct), flag)

    def test_agency_in_buyer_campaign_is_rejected_but_allowed_in_its_own_queue(self):
        as_buyer = account(is_recruiting_agency=True, employee_count=60)
        self.assertIn("agency_in_buyer_campaign", codes(as_buyer))

        as_partner = account(
            segment="staffing_partner", is_recruiting_agency=True, employee_count=60
        )
        self.assertNotIn("agency_in_buyer_campaign", codes(as_partner))

    def test_roles_outside_delivery_capability(self):
        result = codes(
            account(
                openings=[
                    job(f"Counsel {i}", req=f"r{i}", age=20, department="legal")
                    for i in range(4)
                ]
            )
        )
        self.assertIn("no_relevant_openings", result)


class QuarantineTests(unittest.TestCase):
    def test_uncertain_domain_match_is_quarantined_not_rejected(self):
        result = codes(account(domain_match_confidence=0.5))
        self.assertEqual(result["uncertain_domain_match"], disqualifiers.QUARANTINE)

    def test_subsidiary_needs_resolution(self):
        result = codes(account(parent_domain="parent.com"))
        self.assertEqual(result["subsidiary_resolution"], disqualifiers.QUARANTINE)

    def test_recently_expanded_ta_team_without_aged_roles(self):
        result = codes(
            account(
                recruiting_team_recently_expanded=True,
                openings=[job(req=f"r{i}", age=10) for i in range(8)],
            )
        )
        self.assertEqual(result["ta_team_expanded"], disqualifiers.QUARANTINE)

    def test_expanded_ta_team_with_aged_roles_still_qualifies(self):
        result = codes(
            account(
                recruiting_team_recently_expanded=True,
                openings=[job(req=f"r{i}", age=80) for i in range(8)],
            )
        )
        self.assertNotIn("ta_team_expanded", result)

    def test_stale_job_data_is_quarantined(self):
        result = codes(
            account(openings=[job(req=f"r{i}", age=60, last_seen=45) for i in range(6)])
        )
        self.assertEqual(result["stale_hiring_data"], disqualifiers.QUARANTINE)

    def test_unverifiable_postings_are_quarantined_not_rejected(self):
        result = codes(
            account(
                openings=[
                    job(req=f"r{i}", age=20, apply_status=ApplyStatus.UNCHECKED)
                    for i in range(5)
                ]
            )
        )
        self.assertEqual(result["openings_unverified"], disqualifiers.QUARANTINE)

    def test_missing_buyer_is_quarantined(self):
        self.assertEqual(
            codes(account(people=[]))["no_buyer_identified"], disqualifiers.QUARANTINE
        )


class ActionPrecedenceTests(unittest.TestCase):
    def test_reject_beats_quarantine(self):
        acct = account(hiring_freeze=True, parent_domain="parent.com")
        results = disqualifiers.evaluate(
            acct,
            build_profile(acct.openings, as_of=AS_OF, caps=CONFIG.capabilities),
            CONFIG,
            as_of=AS_OF,
        )
        self.assertEqual(disqualifiers.worst_action(results), disqualifiers.REJECT)

    def test_clean_account_has_no_disqualifiers(self):
        clean = account(
            openings=[job(req=f"r{i}", age=40) for i in range(8)],
            people=[person()],
        )
        self.assertEqual(codes(clean), {})


if __name__ == "__main__":
    unittest.main()
