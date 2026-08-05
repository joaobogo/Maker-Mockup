import json
import unittest
import urllib.error

from taasflow_intent.config import EngineConfig
from taasflow_intent.delivery.adaptive_card import (
    CARD_CONTENT_TYPE,
    CONTROLS,
    build_card,
    build_message,
)
from taasflow_intent.delivery.teams import DeliveryError, TeamsDelivery
from taasflow_intent.loader import load_accounts
from taasflow_intent.pipeline import run_cycle
from tests.helpers import AS_OF


CONFIG = EngineConfig()


def sample_cycle():
    return run_cycle(load_accounts("data/sample_accounts.json"), CONFIG, as_of=AS_OF)


class CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = sample_cycle()
        cls.card = build_card(cls.result.dossiers["acme.io"], requires_manual_review=True)

    def test_card_is_valid_adaptive_card_json(self):
        self.assertEqual(self.card["type"], "AdaptiveCard")
        self.assertTrue(self.card["version"])
        json.dumps(self.card)  # must be serialisable as-is

    def test_headline_carries_company_and_tier(self):
        headline = self.card["body"][0]["text"]
        self.assertIn("Acme Technologies", headline)
        self.assertIn("Intent Tier A", headline)

    def test_three_scores_are_shown_separately(self):
        columns = self.card["body"][2]["columns"]
        labels = [c["items"][0]["text"] for c in columns]
        self.assertEqual(labels, ["ICP fit", "Intent", "Confidence"])

    def test_every_feedback_control_is_present(self):
        titles = [a["title"] for a in self.card["actions"]]
        self.assertEqual(titles, [title for title, _ in CONTROLS])
        for action in self.card["actions"]:
            self.assertEqual(action["data"]["domain"], "acme.io")
            self.assertIn("outcome", action["data"])

    def test_card_contains_evidence_links_and_a_recommended_action(self):
        text = json.dumps(self.card)
        self.assertIn("**Evidence**", text)
        self.assertIn("Recommended action", text)
        self.assertIn("acme.io/careers", text)

    def test_supervised_period_is_flagged(self):
        self.assertIn("Supervised period", json.dumps(self.card))

    def test_message_envelope_matches_the_teams_webhook_contract(self):
        message = build_message([self.card], summary="queue")
        self.assertEqual(message["type"], "message")
        self.assertEqual(
            message["attachments"][0]["contentType"], CARD_CONTENT_TYPE
        )


class DeliveryTests(unittest.TestCase):
    def test_dry_run_sends_nothing_but_records_the_payload(self):
        delivery = TeamsDelivery(dry_run=True)
        sent = delivery.send_cycle(sample_cycle(), CONFIG)
        self.assertEqual(sent, 1)
        self.assertEqual(len(delivery.sent), 1)

    def test_an_empty_cycle_posts_an_honest_nothing_qualified_card(self):
        from taasflow_intent.pipeline import CycleResult

        delivery = TeamsDelivery(dry_run=True)
        sent = delivery.send_cycle(CycleResult(as_of=AS_OF), CONFIG)
        self.assertEqual(sent, 0)
        body = json.dumps(delivery.sent[0])
        self.assertIn("no accounts cleared the bar", body)
        self.assertIn("Nothing was manufactured", body)

    def test_cards_go_out_in_batches(self):
        result = sample_cycle()
        # Duplicate the one real lead to exercise batching.
        result.delivered = result.delivered * 7
        delivery = TeamsDelivery(dry_run=True)
        sent = delivery.send_cycle(result, CONFIG, batch_size=3)
        self.assertEqual(sent, 7)
        self.assertEqual(len(delivery.sent), 3)

    def test_transient_failures_are_retried_then_raised(self):
        attempts = []

        def failing_opener(request, timeout=None):
            attempts.append(request)
            raise urllib.error.URLError("boom")

        delivery = TeamsDelivery(
            webhook_url="https://example.com/hook",
            opener=failing_opener,
            max_attempts=2,
        )
        # Avoid the real backoff sleep in tests.
        import taasflow_intent.delivery.teams as teams_module

        original_sleep = teams_module.time.sleep
        teams_module.time.sleep = lambda _: None
        try:
            with self.assertRaises(DeliveryError):
                delivery.send_cycle(sample_cycle(), CONFIG)
        finally:
            teams_module.time.sleep = original_sleep
        self.assertEqual(len(attempts), 2)


if __name__ == "__main__":
    unittest.main()
