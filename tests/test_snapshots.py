import unittest
from datetime import timedelta

from taasflow_intent.models import ApplyStatus, Verification
from taasflow_intent.snapshots import SnapshotStore
from tests.helpers import AS_OF, job


def week(n: int):
    """Pull dates, oldest first: week(0) is 4 weeks before AS_OF."""
    return AS_OF - timedelta(days=28 - 7 * n)


class ConfirmationTests(unittest.TestCase):
    """Snapshot diffing is what replaces the careers-page check."""

    def test_a_single_sighting_is_not_confirmed_active(self):
        store = SnapshotStore()
        store.record_pull("acme.io", [job("Backend Engineer", req="R-1")], on=week(0))

        openings = store.for_account("acme.io").active_openings(as_of=week(0))
        self.assertEqual(len(openings), 1)
        self.assertIs(openings[0].apply_status, ApplyStatus.UNCHECKED)
        self.assertIs(openings[0].verification, Verification.SINGLE_SIGHTING)

    def test_a_second_pull_confirms_the_posting(self):
        store = SnapshotStore()
        posting = [job("Backend Engineer", req="R-1")]
        store.record_pull("acme.io", posting, on=week(0))
        store.record_pull("acme.io", posting, on=week(1))

        opening = store.for_account("acme.io").active_openings(as_of=week(1))[0]
        self.assertIs(opening.apply_status, ApplyStatus.OK)
        self.assertIs(opening.verification, Verification.SNAPSHOT)
        self.assertEqual(opening.seen_in_pulls, 2)

    def test_a_posting_that_drops_out_of_the_feed_is_closed(self):
        store = SnapshotStore()
        store.record_pull(
            "acme.io", [job("Backend Engineer", req="R-1"), job("PM", req="R-2")], on=week(0)
        )
        store.record_pull("acme.io", [job("Backend Engineer", req="R-1")], on=week(1))

        titles = [o.title for o in store.for_account("acme.io").active_openings(as_of=week(1))]
        self.assertEqual(titles, ["Backend Engineer"])

    def test_a_returning_posting_counts_as_a_repost(self):
        store = SnapshotStore()
        role = [job("Backend Engineer", req="R-1")]
        store.record_pull("acme.io", role, on=week(0))
        store.record_pull("acme.io", [], on=week(1))
        diff = store.record_pull("acme.io", role, on=week(2))

        self.assertEqual(len(diff.reopened), 1)
        opening = store.for_account("acme.io").active_openings(as_of=week(2))[0]
        self.assertEqual(opening.repost_count, 1)

    def test_rerunning_the_same_day_does_not_count_as_a_second_pull(self):
        store = SnapshotStore()
        role = [job("Backend Engineer", req="R-1")]
        store.record_pull("acme.io", role, on=week(0))
        store.record_pull("acme.io", role, on=week(0))

        account = store.for_account("acme.io")
        self.assertEqual(account.pulls, 1)
        self.assertIs(
            account.active_openings(as_of=week(0))[0].apply_status, ApplyStatus.UNCHECKED
        )

    def test_first_seen_survives_a_provider_resetting_its_dates(self):
        store = SnapshotStore()
        store.record_pull("acme.io", [job("Backend Engineer", req="R-1", age=1)], on=week(0))
        # The provider re-posts the same requisition as brand new.
        store.record_pull("acme.io", [job("Backend Engineer", req="R-1", age=0)], on=week(2))

        opening = store.for_account("acme.io").active_openings(as_of=week(2))[0]
        self.assertLessEqual(opening.first_seen, week(0))


class BaselineTests(unittest.TestCase):
    def test_the_baseline_is_what_we_observed_not_what_survived(self):
        store = SnapshotStore()
        four_weeks = [job(f"Role {i}", req=f"R-{i}") for i in range(10)]
        store.record_pull("acme.io", four_weeks, on=week(0))
        # Six of the ten were filled; four remain, plus eight new ones.
        now = four_weeks[:4] + [job(f"New {i}", req=f"N-{i}") for i in range(8)]
        store.record_pull("acme.io", now, on=week(4))

        baseline = store.baseline("acme.io", as_of=week(4), days=28)
        self.assertEqual(baseline, 10)

    def test_no_baseline_is_returned_when_history_does_not_reach_back(self):
        store = SnapshotStore()
        store.record_pull("acme.io", [job(req="R-1")], on=AS_OF)
        self.assertIsNone(store.baseline("acme.io", as_of=AS_OF, days=30))

    def test_an_unknown_account_has_no_baseline(self):
        self.assertIsNone(SnapshotStore().baseline("nope.com", as_of=AS_OF))


class CoverageTests(unittest.TestCase):
    def test_coverage_notes_state_what_history_cannot_support(self):
        store = SnapshotStore()
        self.assertIn(
            "no job-posting history",
            store.for_account("acme.io").coverage_note(as_of=AS_OF),
        )

        store.record_pull("acme.io", [job(req="R-1")], on=AS_OF)
        self.assertIn(
            "first pull", store.for_account("acme.io").coverage_note(as_of=AS_OF)
        )

    def test_a_short_history_is_flagged_as_a_partial_baseline(self):
        store = SnapshotStore()
        store.record_pull("acme.io", [job(req="R-1")], on=AS_OF - timedelta(days=10))
        store.record_pull("acme.io", [job(req="R-1")], on=AS_OF)
        self.assertIn(
            "partial baseline", store.for_account("acme.io").coverage_note(as_of=AS_OF)
        )

    def test_a_mature_history_has_nothing_to_disclose(self):
        store = SnapshotStore()
        for days in (35, 28, 21, 14, 7, 0):
            store.record_pull(
                "acme.io", [job(req="R-1")], on=AS_OF - timedelta(days=days)
            )
        self.assertIsNone(store.for_account("acme.io").coverage_note(as_of=AS_OF))


class PersistenceTests(unittest.TestCase):
    def test_snapshots_round_trip_through_disk(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshots.json"
            store = SnapshotStore.load(path)
            store.record_pull("acme.io", [job(req="R-1")], on=week(0))
            store.record_pull("acme.io", [job(req="R-1")], on=week(1))
            store.save()

            reloaded = SnapshotStore.load(path)
            opening = reloaded.for_account("acme.io").active_openings(as_of=week(1))[0]
            self.assertIs(opening.apply_status, ApplyStatus.OK)
            self.assertEqual(reloaded.for_account("acme.io").pulls, 2)


if __name__ == "__main__":
    unittest.main()
