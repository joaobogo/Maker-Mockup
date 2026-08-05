import unittest
from datetime import date, timedelta

from taasflow_intent.config import SCORING_PROFILES, EngineConfig
from taasflow_intent.delivery import build_card
from taasflow_intent.evidence import build_dossier, missing_fields
from taasflow_intent.models import ClaimKind, Disposition, Lane, SourceKind
from taasflow_intent.pipeline import evaluate_account, run_cycle
from taasflow_intent.sources import engagement_universe
from taasflow_intent.sources.linkedin import (
    EngagementRecord,
    ingest_engagement,
    parse_engagement_file,
)
from tests.helpers import AS_OF, ago


CONFIG = EngineConfig.for_profile("linkedin_only")


def engagement(
    person="https://www.linkedin.com/in/jane-smith-ta",
    kind="comment",
    *,
    days_ago=2,
    text="This is us. We can't find senior backend engineers.",
    title="VP Talent Acquisition",
    domain="acme.io",
    name="Jane Smith",
    url="https://www.linkedin.com/posts/taasflow_shortlists-1",
):
    return EngagementRecord(
        person_linkedin_url=person,
        engagement_type=kind,
        observed_on=ago(days_ago),
        url=url,
        text=text,
        content_title="Why most shortlists fail",
        person_name=name,
        person_title=title,
        company="Acme",
        domain=domain,
    )


def score(records, segment="series_a_c", config=CONFIG):
    ingest = ingest_engagement(records, as_of=AS_OF)
    accounts = engagement_universe(ingest, segment=segment, as_of=AS_OF)
    return [evaluate_account(a, config, as_of=AS_OF) for a in accounts]


class ProfileTests(unittest.TestCase):
    def test_the_mvp_profile_totals_one_hundred(self):
        self.assertEqual(sum(SCORING_PROFILES["linkedin_only"].values()), 100)

    def test_brand_engagement_is_the_largest_single_factor(self):
        weights = SCORING_PROFILES["linkedin_only"]
        self.assertEqual(max(weights, key=weights.get), "first_party")


class EngagementIsFirstPartyTests(unittest.TestCase):
    """Engagement with our own presence is first-party, not inferred."""

    def test_owned_linkedin_is_authoritative_for_first_party(self):
        signal = ingest_engagement([engagement()], as_of=AS_OF).signals[0]
        evidence = signal.evidence[0]
        self.assertIs(evidence.source, SourceKind.LINKEDIN_OWNED)
        self.assertIs(evidence.claim, ClaimKind.FIRST_PARTY)
        self.assertTrue(evidence.is_authoritative)

    def test_someone_elses_post_is_not_first_party(self):
        from taasflow_intent.models import Evidence

        stranger = Evidence(
            source=SourceKind.LINKEDIN,
            url="https://www.linkedin.com/posts/someone-else",
            observed_at=ago(1),
            claim=ClaimKind.FIRST_PARTY,
        )
        self.assertFalse(stranger.is_authoritative)

    def test_a_comment_describing_pain_outranks_a_generic_one(self):
        pain = ingest_engagement([engagement()], as_of=AS_OF).signals[0]
        generic = ingest_engagement(
            [engagement(text="Great post, thanks for sharing!")], as_of=AS_OF
        ).signals[0]
        self.assertEqual(pain.key, "commented_hiring_pain")
        self.assertEqual(generic.key, "commented_taasflow_post")

    def test_the_quote_is_always_carried_with_the_signal(self):
        signal = ingest_engagement([engagement()], as_of=AS_OF).signals[0]
        self.assertIn("backend engineers", signal.evidence[0].snippet)


class DerivedPatternTests(unittest.TestCase):
    """Patterns a human scanning notifications would miss."""

    def test_repeat_engagement_is_detected(self):
        keys = {
            s.key
            for s in ingest_engagement(
                [engagement(), engagement(kind="profile_view", days_ago=1, text="")],
                as_of=AS_OF,
            ).signals
        }
        self.assertIn("repeat_brand_engagement", keys)

    def test_two_people_from_one_company_is_a_committee_forming(self):
        keys = {
            s.key
            for s in ingest_engagement(
                [
                    engagement(),
                    engagement(
                        person="https://www.linkedin.com/in/dan-ortiz",
                        kind="reaction",
                        name="Dan Ortiz",
                        title="Chief Operating Officer",
                        text="",
                    ),
                ],
                as_of=AS_OF,
            ).signals
        }
        self.assertIn("colleague_also_engaged", keys)

    def test_one_person_engaging_once_produces_neither(self):
        keys = {s.key for s in ingest_engagement([engagement()], as_of=AS_OF).signals}
        self.assertNotIn("repeat_brand_engagement", keys)
        self.assertNotIn("colleague_also_engaged", keys)

    def test_engagement_without_a_citation_is_dropped(self):
        ingest = ingest_engagement([engagement(url="")], as_of=AS_OF)
        # The profile URL is the fallback citation, so this still stands up.
        self.assertTrue(ingest.signals)

        blind = ingest_engagement(
            [EngagementRecord(person_linkedin_url="", observed_on=ago(1))], as_of=AS_OF
        )
        self.assertEqual(blind.signals, [])
        self.assertTrue(blind.dropped)


class ZeroCreditDeliveryTests(unittest.TestCase):
    """The MVP must deliver a usable lead with no Apollo spend at all."""

    def test_a_strong_engagement_delivers_without_any_hiring_data(self):
        scored = score(
            [
                engagement(),
                engagement(kind="profile_view", days_ago=1, text=""),
                engagement(
                    person="https://www.linkedin.com/in/dan-ortiz",
                    kind="reaction",
                    name="Dan Ortiz",
                    title="Chief Operating Officer",
                    text="",
                ),
            ]
        )[0]
        self.assertIs(scored.disposition, Disposition.DELIVER)
        self.assertEqual(scored.committee.primary.name, "Jane Smith")
        self.assertEqual(scored.hiring.relevant_count, 0)

    def test_an_inbound_message_alone_is_enough(self):
        scored = score(
            [
                engagement(
                    kind="message",
                    text="Can you send pricing? We're opening 12 roles.",
                    url="https://www.linkedin.com/messaging/thread-88",
                )
            ]
        )[0]
        self.assertIs(scored.disposition, Disposition.DELIVER)

    def test_a_single_reaction_is_not_enough(self):
        scored = score(
            [engagement(kind="reaction", text="", title="Recruitment Consultant")]
        )[0]
        self.assertIsNot(scored.disposition, Disposition.DELIVER)

    def test_the_engaged_person_becomes_the_primary_over_a_senior_colleague(self):
        # The COO is the more senior seat, but the TA lead is who spoke to us.
        scored = score(
            [
                engagement(),
                engagement(
                    person="https://www.linkedin.com/in/dan-ortiz",
                    kind="reaction",
                    name="Dan Ortiz",
                    title="Chief Operating Officer",
                    text="",
                ),
            ]
        )[0]
        self.assertEqual(scored.committee.primary.title, "VP Talent Acquisition")

    def test_missing_hiring_data_is_stated_not_hidden(self):
        scored = score([engagement()])[0]
        blob = " ".join(scored.validation_notes + scored.unverified)
        self.assertIn("no verified openings found yet", blob)

    def test_absent_hiring_evidence_is_not_scored_as_a_negative(self):
        scored = score([engagement()])[0]
        keys = {f.key for f in scored.intent.factors}
        self.assertNotIn("verified_openings", keys)
        self.assertLess(scored.intent.available_points, 100)
        self.assertIn("absent, not negative", scored.intent.availability_note)


class GuardrailTests(unittest.TestCase):
    """What the engagement lane must still refuse to do."""

    def test_an_unverifiable_person_is_not_delivered(self):
        # No title captured means we never saw their live profile.
        scored = score([engagement(title="")])[0]
        self.assertIsNot(scored.disposition, Disposition.DELIVER)

    def test_a_stale_engagement_goes_to_review(self):
        scored = score([engagement(days_ago=40), engagement(days_ago=39, kind="reaction", text="")])[0]
        self.assertIsNot(scored.disposition, Disposition.DELIVER)
        self.assertTrue(
            any("cold outreach" in n or "expired" in n for n in scored.validation_notes)
            or scored.disposition is Disposition.BELOW_THRESHOLD
        )

    def test_do_not_contact_still_wins(self):
        from taasflow_intent.models import CrmState

        ingest = ingest_engagement([engagement()], as_of=AS_OF)
        accounts = engagement_universe(ingest, segment="series_a_c", as_of=AS_OF)
        accounts[0].company.crm = CrmState(do_not_contact=True)
        scored = evaluate_account(accounts[0], CONFIG, as_of=AS_OF)
        self.assertIs(scored.disposition, Disposition.REJECT)

    def test_an_engagement_with_no_company_is_not_a_lead(self):
        ingest = ingest_engagement([engagement(domain="")], as_of=AS_OF)
        self.assertEqual(
            engagement_universe(ingest, segment="series_a_c", as_of=AS_OF), []
        )

    def test_the_lane_is_recorded_on_the_account(self):
        ingest = ingest_engagement([engagement()], as_of=AS_OF)
        account = engagement_universe(ingest, segment="series_a_c", as_of=AS_OF)[0]
        self.assertIs(account.lane, Lane.ENGAGEMENT)


class DossierAndCardTests(unittest.TestCase):
    def test_an_engagement_lead_is_complete_without_hiring_fields(self):
        scored = score([engagement(), engagement(kind="profile_view", days_ago=1, text="")])[0]
        dossier = build_dossier(scored, CONFIG, as_of=AS_OF)
        self.assertEqual(missing_fields(dossier), [])
        self.assertEqual(dossier.lane, "engagement")

    def test_an_outbound_lead_still_needs_its_hiring_fields(self):
        scored = score([engagement()])[0]
        dossier = build_dossier(scored, CONFIG, as_of=AS_OF)
        dossier.lane = "outbound"
        self.assertIn("roles_last_seen", missing_fields(dossier))

    def test_the_card_leads_with_what_they_said(self):
        import json

        scored = score([engagement(), engagement(kind="profile_view", days_ago=1, text="")])[0]
        dossier = build_dossier(scored, CONFIG, as_of=AS_OF)
        card = build_card(dossier, thresholds=(55, 70, 75))
        text = json.dumps(card)
        self.assertIn("They came to you", text)
        self.assertIn("backend engineers", text)
        self.assertIn("reply in the thread they started", text)

    def test_the_dossier_quotes_the_strongest_engagement(self):
        scored = score(
            [engagement(kind="reaction", text="", days_ago=1), engagement(days_ago=3)]
        )[0]
        dossier = build_dossier(scored, CONFIG, as_of=AS_OF)
        self.assertIn("backend engineers", dossier.engagement_quote)
        self.assertEqual(dossier.engagement_days_ago, 3)


class FixtureTests(unittest.TestCase):
    def test_the_shipped_sample_runs_end_to_end(self):
        records = parse_engagement_file("data/sample_engagement.csv")
        ingest = ingest_engagement(records, as_of=AS_OF)
        accounts = engagement_universe(ingest, segment="series_a_c", as_of=AS_OF)
        result = run_cycle(accounts, CONFIG, as_of=AS_OF)

        delivered = {s.account.domain for s in result.delivered}
        self.assertEqual(delivered, {"acme.io", "globex.com"})
        # A lone reaction and a stale follow from an engineer do not qualify.
        self.assertNotIn("talentbridge.io", delivered)
        self.assertNotIn("northwind.com", delivered)


if __name__ == "__main__":
    unittest.main()
