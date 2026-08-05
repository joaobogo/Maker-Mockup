import unittest
from datetime import timedelta

from taasflow_intent.config import EngineConfig
from taasflow_intent.feedback import Outcome
from taasflow_intent.pipeline import evaluate_account, run_cycle
from taasflow_intent.store import HistoryStore
from tests.helpers import AS_OF, job, person, signal
from tests.test_pipeline import strong_account


CONFIG = EngineConfig()


def scored(domain="strong.com", **overrides):
    return evaluate_account(strong_account(domain, **overrides), CONFIG, as_of=AS_OF)


class SuppressionTests(unittest.TestCase):
    def test_a_freshly_delivered_account_is_not_delivered_again(self):
        store = HistoryStore()
        lead = scored()
        store.record_delivery(lead, as_of=AS_OF)

        result = run_cycle(
            [strong_account()], CONFIG, as_of=AS_OF + timedelta(days=3), history=store
        )
        self.assertEqual(result.delivered, [])
        self.assertEqual(len(result.suppressed), 1)
        self.assertIn("already delivered", result.suppressed[0][1])

    def test_the_account_returns_after_its_recheck_date(self):
        config = EngineConfig()
        config.delivery.recheck_days = 5
        store = HistoryStore()
        store.record_delivery(
            evaluate_account(strong_account(), config, as_of=AS_OF), as_of=AS_OF
        )
        later = AS_OF + timedelta(days=6)
        # Employment is re-verified before the later run, as it must be for any
        # lead to be deliverable at all.
        refreshed = strong_account(
            people=[
                person("Ana Costa", "Chief People Officer", verified_days_ago=-4, activity_score=0.7),
                person("Dan Ortiz", "Chief Operating Officer", verified_days_ago=-4),
            ]
        )
        result = run_cycle([refreshed], config, as_of=later, history=store)
        self.assertEqual(len(result.delivered), 1)

    def test_a_materially_stronger_picture_reopens_the_account_early(self):
        store = HistoryStore()
        lead = scored()
        store.record_delivery(lead, as_of=AS_OF)
        store.records["strong.com"].relevant_roles = 4  # was a much smaller account

        result = run_cycle(
            [strong_account()], CONFIG, as_of=AS_OF + timedelta(days=3), history=store
        )
        self.assertEqual(len(result.delivered), 1)

    def test_a_rejected_account_is_suppressed_for_months(self):
        store = HistoryStore()
        lead = scored()
        store.record_delivery(lead, as_of=AS_OF)
        store.record_outcome("strong.com", Outcome.REJECTED, on=AS_OF)

        reason = store.suppression_reason(lead, as_of=AS_OF + timedelta(days=60))
        self.assertIsNotNone(reason)
        self.assertIn("rejected", reason)
        # ...and released once the cooling-off window has passed.
        self.assertIsNone(
            store.suppression_reason(lead, as_of=AS_OF + timedelta(days=200))
        )

    def test_wrong_buyer_feedback_lets_a_different_buyer_through(self):
        store = HistoryStore()
        store.record_delivery(scored(), as_of=AS_OF)
        store.record_outcome("strong.com", Outcome.WRONG_BUYER, on=AS_OF)

        # Same account, different primary buyer.
        replacement = strong_account(
            people=[
                person("Marta Kowalski", "Chief People Officer", activity_score=0.9),
                person("Dan Ortiz", "Chief Operating Officer"),
            ]
        )
        result = run_cycle(
            [replacement], CONFIG, as_of=AS_OF + timedelta(days=2), history=store
        )
        self.assertEqual(len(result.delivered), 1)

        # The same buyer, however, stays suppressed.
        again = run_cycle(
            [strong_account()], CONFIG, as_of=AS_OF + timedelta(days=2), history=store
        )
        self.assertEqual(again.delivered, [])

    def test_delivery_records_capture_what_recalibration_needs(self):
        store = HistoryStore()
        lead = scored()
        store.record_delivery(lead, as_of=AS_OF)
        record = store.records["strong.com"]
        self.assertEqual(record.segment, "series_a_c")
        self.assertEqual(record.intent, lead.intent.total)
        self.assertIn("verified_openings", record.factor_points)
        self.assertEqual(len(record.factor_points), len(CONFIG.intent_weights))

    def test_history_round_trips_through_disk(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "history.json"
            store = HistoryStore.load(path)
            store.record_delivery(scored(), as_of=AS_OF)
            store.record_outcome("strong.com", Outcome.APPROVED, on=AS_OF)
            store.save()

            reloaded = HistoryStore.load(path)
            record = reloaded.records["strong.com"]
            self.assertEqual(record.outcome, Outcome.APPROVED)
            self.assertEqual(record.delivered_on, AS_OF)


if __name__ == "__main__":
    unittest.main()
