import unittest

from taasflow_intent.committee import (
    authority_score,
    build_committee,
    classify_title,
    person_is_deliverable,
)
from taasflow_intent.config import EngineConfig
from taasflow_intent.models import BuyerRole
from tests.helpers import AS_OF, person


CONFIG = EngineConfig()
POLICY = CONFIG.signal_policy


def committee(people, segment="series_a_c"):
    return build_committee(
        people, segment=CONFIG.segment(segment), as_of=AS_OF, policy=POLICY
    )


class TitleClassificationTests(unittest.TestCase):
    def test_titles_map_to_buyer_archetypes(self):
        cases = {
            "VP Talent Acquisition": BuyerRole.TA_LEAD,
            "Head of Global Talent Acquisition": BuyerRole.TA_LEAD,
            "Director of Recruiting": BuyerRole.TA_LEAD,
            "Chief People Officer": BuyerRole.CHRO_PEOPLE,
            "CHRO": BuyerRole.CHRO_PEOPLE,
            "Head of People": BuyerRole.CHRO_PEOPLE,
            "Chief Operating Officer": BuyerRole.COO,
            "Co-Founder & CEO": BuyerRole.FOUNDER_CEO,
            "Head of Global Mobility": BuyerRole.GLOBAL_MOBILITY,
            "Talent Acquisition Operations Manager": BuyerRole.TA_OPERATIONS,
            "Procurement Manager": BuyerRole.PROCUREMENT,
            "VP Engineering": BuyerRole.HIRING_EXEC,
            "Software Engineer": BuyerRole.OTHER,
        }
        for title, expected in cases.items():
            self.assertIs(classify_title(title), expected, title)


class DeliverabilityTests(unittest.TestCase):
    def test_person_who_left_is_not_deliverable(self):
        ok, reason = person_is_deliverable(
            person(has_left_company=True), as_of=AS_OF, policy=POLICY
        )
        self.assertFalse(ok)
        self.assertIn("left", reason)

    def test_stale_employment_verification_is_not_deliverable(self):
        ok, reason = person_is_deliverable(
            person(verified_days_ago=45), as_of=AS_OF, policy=POLICY
        )
        self.assertFalse(ok)
        self.assertIn("verified", reason)

    def test_unverified_employment_is_not_deliverable(self):
        ok, _ = person_is_deliverable(
            person(verified_days_ago=None), as_of=AS_OF, policy=POLICY
        )
        self.assertFalse(ok)

    def test_no_purchasing_influence_is_not_deliverable(self):
        ok, reason = person_is_deliverable(
            person("Priya Raman", "Recruiting Coordinator", no_purchasing_influence=True),
            as_of=AS_OF,
            policy=POLICY,
        )
        self.assertFalse(ok)
        self.assertIn("purchasing", reason)


class CommitteeTests(unittest.TestCase):
    def test_one_account_produces_one_primary_and_a_small_committee(self):
        result = committee(
            [
                person("Jane Smith", "VP Talent Acquisition"),
                person("Dan Ortiz", "Chief Operating Officer"),
                person("Ana Costa", "Chief People Officer"),
                person("Leo Marsh", "VP Engineering"),
                person("Kim Park", "Founder & CEO"),
            ]
        )
        self.assertIsNotNone(result.primary)
        self.assertLessEqual(len(result.secondary), 2)
        self.assertEqual(len(result.members), 3)

    def test_segment_priority_decides_the_primary(self):
        people = [
            person("Jane Smith", "VP Talent Acquisition"),
            person("Ana Costa", "Chief People Officer"),
        ]
        # Series A–C leads with People; mid-market leads with TA.
        self.assertEqual(committee(people, "series_a_c").primary.name, "Ana Costa")
        self.assertEqual(committee(people, "mid_market").primary.name, "Jane Smith")

    def test_procurement_is_never_the_opening_contact(self):
        result = committee(
            [
                person("Pat Vega", "Procurement Manager"),
                person("Marta Kowalski", "Head of Global Talent Acquisition"),
            ],
            "enterprise",
        )
        self.assertEqual(result.primary.name, "Marta Kowalski")
        self.assertIn("Pat Vega", [p.name for p in result.secondary])

    def test_duplicate_seats_do_not_fill_the_committee(self):
        result = committee(
            [
                person("Jane Smith", "VP Talent Acquisition"),
                person("Tom Ray", "Director of Talent Acquisition"),
                person("Ana Costa", "Chief People Officer"),
            ],
            "mid_market",
        )
        self.assertEqual(result.primary.name, "Jane Smith")
        self.assertEqual([p.name for p in result.secondary], ["Ana Costa"])
        self.assertIn("Tom Ray", [p.name for p, _ in result.rejected])

    def test_irrelevant_titles_are_rejected(self):
        result = committee([person("Sam Bell", "Software Engineer")])
        self.assertIsNone(result.primary)
        self.assertEqual(result.rejected[0][1], "title has no buyer relevance")

    def test_authority_score_rewards_the_right_seat(self):
        segment = CONFIG.segment("mid_market")
        strong = committee([person("Jane Smith", "VP Talent Acquisition")], "mid_market")
        weak = committee([person("Leo Marsh", "VP Engineering")], "mid_market")
        self.assertGreater(
            authority_score(strong, segment), authority_score(weak, segment)
        )


if __name__ == "__main__":
    unittest.main()
