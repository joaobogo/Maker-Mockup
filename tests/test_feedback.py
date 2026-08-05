import unittest
from datetime import date

from taasflow_intent.config import INTENT_WEIGHTS
from taasflow_intent.feedback import (
    FeedbackEvent,
    FeedbackStore,
    Outcome,
    compute_metrics,
    metrics_by_segment,
    recalibrate_intent_weights,
)


ON = date(2026, 8, 5)


def event(domain, outcome, **kwargs):
    return FeedbackEvent(domain=domain, outcome=outcome, occurred_on=ON, **kwargs)


class MetricTests(unittest.TestCase):
    def test_acceptance_rate_counts_only_judged_leads(self):
        events = [
            event("a.com", Outcome.APPROVED),
            event("b.com", Outcome.APPROVED),
            event("c.com", Outcome.REJECTED),
            event("d.com", Outcome.CONTACTED),  # not a judgement
        ]
        metrics = compute_metrics(events)
        self.assertAlmostEqual(metrics.leadership_acceptance_rate, 2 / 3, places=3)

    def test_evidence_accuracy_penalises_false_signals_and_wrong_companies(self):
        events = [
            event("a.com", Outcome.APPROVED),
            event("b.com", Outcome.FALSE_HIRING_SIGNAL),
            event("c.com", Outcome.WRONG_COMPANY),
            event("d.com", Outcome.APPROVED),
        ]
        self.assertAlmostEqual(compute_metrics(events).evidence_accuracy, 0.5)

    def test_wrong_buyer_does_not_count_against_evidence_accuracy(self):
        events = [event("a.com", Outcome.WRONG_BUYER), event("b.com", Outcome.APPROVED)]
        metrics = compute_metrics(events)
        self.assertEqual(metrics.evidence_accuracy, 1.0)
        self.assertAlmostEqual(metrics.correct_decision_maker_rate, 0.5)

    def test_decision_maker_rate_ignores_leads_where_the_company_was_wrong(self):
        events = [
            event("a.com", Outcome.WRONG_COMPANY),
            event("b.com", Outcome.APPROVED),
        ]
        self.assertEqual(compute_metrics(events).correct_decision_maker_rate, 1.0)

    def test_reply_and_meeting_rates_use_contacted_leads_as_the_denominator(self):
        events = [
            event("a.com", Outcome.CONTACTED),
            event("a.com", Outcome.POSITIVE_REPLY),
            event("a.com", Outcome.MEETING_BOOKED),
            event("b.com", Outcome.CONTACTED),
            event("c.com", Outcome.APPROVED),  # never contacted
        ]
        metrics = compute_metrics(events)
        self.assertAlmostEqual(metrics.positive_reply_rate, 0.5)
        self.assertAlmostEqual(metrics.meeting_rate, 0.5)

    def test_off_target_reports_against_the_brief_goals(self):
        events = [event(f"{i}.com", Outcome.REJECTED) for i in range(10)]
        off = compute_metrics(events).off_target()
        self.assertIn("leadership_acceptance_rate", off)

    def test_metrics_split_by_segment(self):
        events = [
            event("a.com", Outcome.APPROVED, segment="series_a_c"),
            event("b.com", Outcome.REJECTED, segment="enterprise"),
        ]
        by_segment = metrics_by_segment(events)
        self.assertEqual(by_segment["series_a_c"].leadership_acceptance_rate, 1.0)
        self.assertEqual(by_segment["enterprise"].leadership_acceptance_rate, 0.0)

    def test_no_feedback_yields_no_invented_numbers(self):
        metrics = compute_metrics([])
        self.assertEqual(metrics.delivered, 0)
        self.assertIsNone(metrics.leadership_acceptance_rate)


class RecalibrationTests(unittest.TestCase):
    def _population(self, count, winner_factor, loser_factor):
        events = []
        for i in range(count):
            wins = i % 2 == 0
            factors = {k: 5.0 for k in INTENT_WEIGHTS}
            factors[winner_factor if wins else loser_factor] = 20.0
            events.append(
                event(
                    f"{i}.com",
                    Outcome.MEETING_BOOKED if wins else Outcome.REJECTED,
                    factor_points=factors,
                )
            )
        return events

    def test_small_samples_are_left_alone(self):
        weights, note = recalibrate_intent_weights(
            self._population(20, "aged_roles", "buyer_activity"), INTENT_WEIGHTS
        )
        self.assertEqual(weights, dict(INTENT_WEIGHTS))
        self.assertIn("not recalibrated", note)

    def test_weights_move_toward_factors_that_produce_meetings(self):
        events = self._population(120, "aged_roles", "buyer_activity")
        weights, note = recalibrate_intent_weights(events, INTENT_WEIGHTS)
        self.assertGreater(weights["aged_roles"], INTENT_WEIGHTS["aged_roles"])
        self.assertLess(weights["buyer_activity"], INTENT_WEIGHTS["buyer_activity"])
        self.assertIn("recalibrated on 120", note)

    def test_recalibrated_weights_still_total_one_hundred(self):
        weights, _ = recalibrate_intent_weights(
            self._population(120, "capacity_gap", "first_party"), INTENT_WEIGHTS
        )
        self.assertAlmostEqual(sum(weights.values()), 100.0, places=1)

    def test_recalibration_needs_both_successes_and_failures(self):
        events = [
            event(f"{i}.com", Outcome.MEETING_BOOKED, factor_points={"aged_roles": 10.0})
            for i in range(120)
        ]
        _, note = recalibrate_intent_weights(events, INTENT_WEIGHTS)
        self.assertIn("need both", note)


class StoreTests(unittest.TestCase):
    def test_events_round_trip_through_jsonl(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "feedback.jsonl"
            store = FeedbackStore.load(path)
            store.record(event("a.com", Outcome.APPROVED, segment="series_a_c"))
            store.record(event("b.com", Outcome.MEETING_BOOKED, segment="enterprise"))

            reloaded = FeedbackStore.load(path)
            self.assertEqual(len(reloaded.events), 2)
            self.assertEqual(reloaded.events[0].outcome, Outcome.APPROVED)
            self.assertEqual(len(reloaded.for_segment("enterprise")), 1)


if __name__ == "__main__":
    unittest.main()
