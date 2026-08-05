import unittest

from taasflow_intent.models import Signal, SourceKind, Tier
from taasflow_intent.signals import (
    SIGNAL_REGISTRY,
    group_events,
    partition_signals,
    tier_of,
)
from tests.helpers import AS_OF, ago, evidence, signal


class RegistryTests(unittest.TestCase):
    def test_every_signal_has_a_tier_and_a_positive_ttl(self):
        for key, definition in SIGNAL_REGISTRY.items():
            self.assertIsInstance(definition.tier, Tier, key)
            self.assertGreater(definition.ttl_days, 0, key)
            self.assertTrue(0 < definition.strength <= 1.0, key)

    def test_first_party_signals_require_an_authoritative_source(self):
        for key, definition in SIGNAL_REGISTRY.items():
            if definition.tier is Tier.DIRECT_INTENT:
                self.assertTrue(definition.requires_authoritative, key)

    def test_person_signals_never_feed_a_hiring_factor(self):
        hiring_factors = {"verified_openings", "hiring_acceleration", "aged_roles"}
        for key, definition in SIGNAL_REGISTRY.items():
            if definition.tier is Tier.PERSON:
                self.assertNotIn(definition.factor, hiring_factors, key)


class ExpiryTests(unittest.TestCase):
    def test_signals_past_their_ttl_are_not_scored(self):
        fresh = signal("funding_round", age=30)
        stale = signal("funding_round", age=400)
        result = partition_signals([fresh, stale], AS_OF)
        self.assertEqual(result.live, [fresh])
        self.assertEqual(result.expired, [stale])
        self.assertIn("expired", " ".join(result.notes()))

    def test_unknown_signal_keys_are_recorded_not_scored(self):
        made_up = Signal(key="looks_promising", observed_at=ago(1))
        result = partition_signals([made_up], AS_OF)
        self.assertEqual(result.live, [])
        self.assertEqual(result.unknown, [made_up])

    def test_first_party_signal_without_an_authoritative_source_is_dropped(self):
        weak = Signal(
            key="visited_pricing_page",
            observed_at=ago(2),
            evidence=(evidence(SourceKind.INFERRED, age=2),),
        )
        result = partition_signals([weak], AS_OF)
        self.assertEqual(result.unsupported, [weak])
        self.assertEqual(result.live, [])

    def test_first_party_signal_with_first_party_evidence_survives(self):
        strong = Signal(
            key="visited_pricing_page",
            observed_at=ago(2),
            evidence=(evidence(SourceKind.FIRST_PARTY, age=2),),
        )
        self.assertEqual(partition_signals([strong], AS_OF).live, [strong])


class EventGroupingTests(unittest.TestCase):
    """Section 5: one event contributes one primary score."""

    def test_signals_sharing_an_event_collapse_to_one_primary(self):
        funding = signal("funding_round", age=20, event_key="round-c", url="https://a")
        cluster = signal(
            "expansion_hiring_cluster", age=18, event_key="round-c", url="https://b"
        )
        growth = signal(
            "rapid_employee_growth", age=15, event_key="round-c", url="https://c"
        )
        events = group_events([funding, cluster, growth])

        self.assertTrue(events.is_scorable(funding))  # strongest of the three
        self.assertFalse(events.is_scorable(cluster))
        self.assertFalse(events.is_scorable(growth))
        self.assertEqual(len(events.suppressed), 2)

    def test_supporting_sources_raise_corroboration_not_intent(self):
        a = signal("funding_round", age=20, event_key="round-c", url="https://a")
        b = signal("new_office", age=19, event_key="round-c", url="https://b")
        events = group_events([a, b])
        self.assertEqual(events.total_corroborating_sources(), 1)

    def test_unrelated_signals_all_score(self):
        a = signal("funding_round", age=20, event_key="round-c")
        b = signal("new_people_leader", age=10, event_key="new-chro")
        events = group_events([a, b])
        self.assertTrue(events.is_scorable(a))
        self.assertTrue(events.is_scorable(b))

    def test_signals_without_an_event_key_are_always_scorable(self):
        lone = signal("funding_round", age=20)
        self.assertTrue(group_events([lone]).is_scorable(lone))


if __name__ == "__main__":
    unittest.main()
