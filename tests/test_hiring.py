import unittest

from taasflow_intent.config import CapabilityConfig
from taasflow_intent.hiring import build_profile, deduplicate
from taasflow_intent.models import ApplyStatus, SourceKind
from tests.helpers import AS_OF, job


CAPS = CapabilityConfig()


def profile(openings, recruiters=None):
    return build_profile(openings, as_of=AS_OF, caps=CAPS, recruiters=recruiters)


class DeduplicationTests(unittest.TestCase):
    def test_same_requisition_from_two_sources_is_one_role(self):
        careers = job("Solutions Architect", req="R-1", age=10)
        provider = job(
            "Solutions Architect (Remote)",
            req="R-1",
            age=6,
            source=SourceKind.STRUCTURED_PROVIDER,
        )
        merged, duplicates = deduplicate([careers, provider])
        self.assertEqual(len(merged), 1)
        self.assertEqual(duplicates, 1)
        # The earliest sighting wins, so ageing is not reset by a re-crawl.
        self.assertEqual(merged[0].first_seen, careers.first_seen)

    def test_same_title_and_location_without_requisition_is_one_role(self):
        merged, duplicates = deduplicate(
            [job("Backend Engineer", country="US"), job("backend engineer", country="us")]
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(duplicates, 1)

    def test_different_locations_are_different_roles(self):
        merged, _ = deduplicate(
            [job("Backend Engineer", country="US"), job("Backend Engineer", country="GB")]
        )
        self.assertEqual(len(merged), 2)


class ActiveRoleTests(unittest.TestCase):
    def test_unchecked_application_page_is_not_active(self):
        result = profile([job(req="R-1", apply_status=ApplyStatus.UNCHECKED)])
        self.assertEqual(result.active_count, 0)
        self.assertEqual(len(result.unchecked), 1)
        self.assertIn("application-page check", " ".join(result.notes()))

    def test_broken_and_closed_roles_are_dropped(self):
        result = profile(
            [
                job(req="R-1", apply_status=ApplyStatus.BROKEN),
                job("Closed Role", req="R-2", is_closed=True),
            ]
        )
        self.assertEqual(result.active_count, 0)
        self.assertEqual(result.closed_dropped, 2)

    def test_aggregator_only_postings_never_count(self):
        result = profile([job(req="R-1", source=SourceKind.AGGREGATOR)])
        self.assertEqual(result.active_count, 0)
        self.assertEqual(result.aggregator_only_dropped, 1)

    def test_aggregator_posting_confirmed_by_careers_page_counts_once(self):
        result = profile(
            [
                job(req="R-1", source=SourceKind.AGGREGATOR),
                job(req="R-1", source=SourceKind.COMPANY_CAREERS),
            ]
        )
        self.assertEqual(result.active_count, 1)

    def test_evergreen_pipelines_are_dropped(self):
        result = profile([job(req="R-1", is_evergreen=True)])
        self.assertEqual(result.evergreen_dropped, 1)
        self.assertEqual(result.active_count, 0)

    def test_undeliverable_departments_are_active_but_not_relevant(self):
        result = profile([job("General Counsel", req="R-1", department="legal")])
        self.assertEqual(result.active_count, 1)
        self.assertEqual(result.relevant_count, 0)


class HiringMetricTests(unittest.TestCase):
    def test_acceleration_uses_roles_open_a_month_ago_as_the_baseline(self):
        openings = [job(req=f"old-{i}", age=90) for i in range(6)]
        openings += [job(req=f"new-{i}", age=10) for i in range(12)]
        result = profile(openings)
        self.assertEqual(result.relevant_count, 18)
        self.assertEqual(result.baseline_30d_ago, 6)
        self.assertEqual(result.added_last_30d, 12)
        self.assertAlmostEqual(result.change_pct, 200.0)

    def test_no_baseline_leaves_change_undefined_rather_than_infinite(self):
        result = profile([job(req=f"new-{i}", age=5) for i in range(4)])
        self.assertIsNone(result.change_pct)
        self.assertEqual(result.added_last_30d, 4)

    def test_ageing_reposts_and_skill_clusters(self):
        openings = [job(req=f"aged-{i}", age=100, skill="ml") for i in range(3)]
        openings += [job(req="repost", age=50, reposts=2)]
        result = profile(openings)
        self.assertEqual(result.aged_count, 4)
        self.assertEqual(result.long_aged_count, 3)
        self.assertEqual(result.reposted_count, 1)
        self.assertEqual(result.scarce_skill_clusters, ("ml",))

    def test_capacity_ratio(self):
        result = profile([job(req=f"r{i}", age=20) for i in range(12)], recruiters=2)
        self.assertEqual(result.roles_per_recruiter, 6.0)

    def test_unsupported_countries_are_reported(self):
        result = profile([job(req="r1", country="ZZ", age=20)])
        self.assertEqual(result.unsupported_countries, ("ZZ",))


if __name__ == "__main__":
    unittest.main()
