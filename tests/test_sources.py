import unittest
from datetime import date

from taasflow_intent.config import EngineConfig
from taasflow_intent.models import ApplyStatus, ClaimKind, SourceKind, Verification
from taasflow_intent.snapshots import SnapshotStore
from taasflow_intent.sources import merge_people, sync_universe
from taasflow_intent.sources.apollo import (
    ApolloClient,
    CreditBudget,
    CreditExhausted,
    company_from_apollo,
    openings_from_apollo,
    person_from_apollo,
    prequalify,
)
from taasflow_intent.sources.linkedin import (
    ActivityRecord,
    classify_post,
    ingest_activity,
    parse_lead_list,
    presence_signals,
)
from tests.helpers import AS_OF, ago, person


# --------------------------------------------------------------------------
# Apollo
# --------------------------------------------------------------------------


ORG = {
    "id": "5e66b6381e05b4008c8331b8",
    "name": "Acme Technologies",
    "primary_domain": "acme.io",
    "website_url": "https://acme.io",
    "estimated_num_employees": 420,
    "latest_funding_stage": "Series C",
    "industry": "computer software",
    "country": "United States",
    "technology_names": ["Greenhouse", "Segment"],
    "num_jobs": 18,
    "headcount_growth_percent": 34.0,
}

POSTINGS = [
    {
        "id": "ACM-101",
        "title": "Senior Backend Engineer",
        "url": "https://acme.io/careers/senior-backend-engineer",
        "city": "New York",
        "state": "NY",
        "country": "United States",
        "posted_at": "2026-05-23",
        "last_seen_at": "2026-08-04",
    },
    {
        "id": "ACM-107",
        "title": "Product Manager",
        "url": "https://acme.io/careers/product-manager",
        "country": "United Kingdom",
        "posted_at": "2026-07-12",
    },
]


class ApolloMappingTests(unittest.TestCase):
    def test_company_maps_from_the_organizations_bucket(self):
        company = company_from_apollo(ORG, observed_on=AS_OF)
        self.assertEqual(company.domain, "acme.io")
        self.assertEqual(company.employee_count, 420)
        self.assertEqual(company.stage, "series_c")
        self.assertEqual(company.ats, "greenhouse")

    def test_company_maps_from_the_saved_accounts_bucket(self):
        saved = {**ORG, "domain": "acme.io", "organization_id": ORG["id"]}
        saved.pop("primary_domain")
        self.assertEqual(company_from_apollo(saved, observed_on=AS_OF).domain, "acme.io")

    def test_company_evidence_claims_identity_not_hiring(self):
        company = company_from_apollo(ORG, observed_on=AS_OF)
        self.assertIs(company.evidence[0].claim, ClaimKind.IDENTITY)

    def test_postings_arrive_unconfirmed(self):
        openings = openings_from_apollo(POSTINGS, observed_on=AS_OF, domain="acme.io")
        self.assertEqual(len(openings), 2)
        for opening in openings:
            self.assertIs(opening.apply_status, ApplyStatus.UNCHECKED)
            self.assertIs(opening.verification, Verification.SINGLE_SIGHTING)
            self.assertIs(opening.source, SourceKind.APOLLO_JOBS)

    def test_postings_get_country_codes_and_derived_departments(self):
        backend, pm = openings_from_apollo(POSTINGS, observed_on=AS_OF)
        self.assertEqual(backend.country, "US")
        self.assertEqual(backend.department, "engineering")
        self.assertEqual(backend.skill_family, "backend")
        self.assertEqual(pm.country, "GB")
        self.assertEqual(pm.department, "product")

    def test_person_is_verified_as_of_the_pull(self):
        raw = {
            "id": "p1",
            "first_name": "Jane",
            "last_name": "Smith",
            "title": "VP Talent Acquisition",
            "linkedin_url": "https://www.linkedin.com/in/jane-smith-ta",
            "organization": {"primary_domain": "acme.io"},
        }
        mapped = person_from_apollo(raw, observed_on=AS_OF)
        self.assertEqual(mapped.employment_verified_at, AS_OF)
        self.assertIs(mapped.evidence[0].claim, ClaimKind.IDENTITY)


class CreditBudgetTests(unittest.TestCase):
    def test_the_ceiling_is_enforced(self):
        budget = CreditBudget(limit=2)
        budget.spend(on="a")
        budget.spend(on="b")
        self.assertFalse(budget.can_spend())
        with self.assertRaises(CreditExhausted):
            budget.spend(on="c")

    def test_paid_calls_consume_credits_and_free_calls_do_not(self):
        budget = CreditBudget(limit=3)
        client = ApolloClient(
            budget=budget, transport=lambda method, url, payload: {"organizations": []}
        )
        client.search_companies()
        client.job_postings("5e66b6381e05b4008c8331b8")
        client.search_people(person_titles=["chro"])
        self.assertEqual(budget.spent, 2)

    def test_skipped_accounts_are_recorded_not_silently_dropped(self):
        budget = CreditBudget(limit=0)
        budget.skip("acme.io", "credit ceiling reached")
        self.assertIn("not enriched for budget", budget.report())


class PrequalificationTests(unittest.TestCase):
    """The cheap gate: everything here comes from the bulk search response."""

    def test_a_busy_company_is_worth_a_credit(self):
        candidate = prequalify(ORG, observed_on=AS_OF, min_jobs=5)
        self.assertTrue(candidate.prequalified)
        self.assertEqual(candidate.active_job_count, 18)

    def test_a_quiet_company_is_not_enriched(self):
        candidate = prequalify({**ORG, "num_jobs": 2}, observed_on=AS_OF, min_jobs=5)
        self.assertFalse(candidate.prequalified)
        self.assertIn("below the gate", candidate.reason)

    def test_a_company_without_an_organization_id_cannot_be_enriched(self):
        raw = {k: v for k, v in ORG.items() if k != "id"}
        self.assertFalse(prequalify(raw, observed_on=AS_OF, min_jobs=5).prequalified)

    def test_out_of_footprint_hiring_is_gated_out(self):
        candidate = prequalify(
            {**ORG, "job_locations": ["Tokyo, Japan"]},
            observed_on=AS_OF,
            min_jobs=5,
            supported_countries=("US", "GB"),
        )
        self.assertFalse(candidate.prequalified)
        self.assertIn("outside the delivery footprint", candidate.reason)


# --------------------------------------------------------------------------
# LinkedIn
# --------------------------------------------------------------------------


LEAD_CSV = """First Name,Last Name,Title,Profile URL,Company,Website,Connection,Shared Connections,Last Activity
Jane,Smith,VP Talent Acquisition,https://www.linkedin.com/in/jane-smith-ta,Acme,acme.io,2nd,7,2026-07-31
Dan,Ortiz,Chief Operating Officer,https://www.linkedin.com/in/dan-ortiz,Acme,acme.io,3rd,1,
Nameless,,,,Acme,acme.io,1st,0,
"""


class LeadListTests(unittest.TestCase):
    def test_sales_navigator_headers_are_matched_loosely(self):
        people = parse_lead_list(LEAD_CSV, observed_on=AS_OF)
        self.assertEqual([p.name for p in people], ["Jane Smith", "Dan Ortiz"])
        jane = people[0]
        self.assertEqual(jane.title, "VP Talent Acquisition")
        self.assertEqual(jane.company_domain, "acme.io")
        self.assertEqual(jane.linkedin.connection_degree, 2)
        self.assertEqual(jane.linkedin.mutual_connections, 7)

    def test_a_list_export_never_counts_as_employment_verification(self):
        for p in parse_lead_list(LEAD_CSV, observed_on=AS_OF):
            self.assertIsNone(p.employment_verified_at)

    def test_reachability_ranks_a_warm_active_contact_above_a_cold_one(self):
        jane, dan = parse_lead_list(LEAD_CSV, observed_on=AS_OF)[:2]
        self.assertGreater(jane.reachability(AS_OF), dan.reachability(AS_OF))

    def test_opening_move_reflects_the_route_in(self):
        jane, dan = parse_lead_list(LEAD_CSV, observed_on=AS_OF)[:2]
        self.assertIn("connection request", jane.linkedin.best_opening_move)
        self.assertIn("connection request", dan.linkedin.best_opening_move)


class PostClassificationTests(unittest.TestCase):
    def test_hiring_pain_and_urgency_are_distinguished(self):
        self.assertEqual(
            classify_post("These roles have been open for months, we can't find people"),
            "buyer_posted_hiring_pain",
        )
        self.assertEqual(
            classify_post("We're hiring! 6 open roles on my team"),
            "buyer_shared_urgent_roles",
        )
        self.assertEqual(
            classify_post("Our cost per hire has doubled this year"),
            "buyer_discussed_recruiting_cost",
        )

    def test_an_unclassifiable_post_returns_nothing(self):
        self.assertIsNone(classify_post("Congratulations on the new office!"))


class ActivityIngestTests(unittest.TestCase):
    def test_a_classified_post_becomes_a_signal_carrying_its_quote(self):
        ingest = ingest_activity(
            [
                ActivityRecord(
                    domain="acme.io",
                    url="https://www.linkedin.com/posts/jane-1",
                    observed_on=ago(5),
                    person_linkedin_url="https://www.linkedin.com/in/jane-smith-ta",
                    text="We can't find senior backend engineers anywhere",
                )
            ]
        )
        signal = ingest.signals[0]
        self.assertEqual(signal.key, "buyer_posted_hiring_pain")
        self.assertIn("backend engineers", signal.evidence[0].snippet)
        self.assertIs(signal.evidence[0].claim, ClaimKind.PERSON_ACTIVITY)

    def test_an_unclassifiable_post_is_recorded_not_guessed_at(self):
        ingest = ingest_activity(
            [
                ActivityRecord(
                    domain="acme.io",
                    url="https://www.linkedin.com/posts/x",
                    observed_on=ago(2),
                    text="Great weekend at the conference",
                )
            ]
        )
        self.assertEqual(ingest.signals, [])
        self.assertTrue(ingest.unclassified)

    def test_activity_without_a_url_or_date_cannot_become_evidence(self):
        ingest = ingest_activity(
            [ActivityRecord(domain="acme.io", text="We're hiring!", observed_on=ago(1))]
        )
        self.assertEqual(ingest.signals, [])
        self.assertTrue(ingest.dropped)

    def test_company_page_posts_claim_a_company_event(self):
        ingest = ingest_activity(
            [
                ActivityRecord(
                    domain="acme.io",
                    url="https://www.linkedin.com/company/acme/posts/1",
                    observed_on=ago(3),
                    activity_type="company_expansion_post",
                    text="Opening our Berlin office",
                )
            ]
        )
        self.assertEqual(ingest.signals[0].key, "company_page_expansion_post")
        self.assertIs(ingest.signals[0].evidence[0].claim, ClaimKind.COMPANY_EVENT)

    def test_signals_are_grouped_by_domain_for_the_right_account(self):
        ingest = ingest_activity(
            [
                ActivityRecord(
                    domain="acme.io",
                    url="https://l.i/1",
                    observed_on=ago(1),
                    text="We're hiring",
                ),
                ActivityRecord(
                    domain="globex.com",
                    url="https://l.i/2",
                    observed_on=ago(1),
                    text="We're hiring",
                ),
            ]
        )
        self.assertEqual(set(ingest.by_domain), {"acme.io", "globex.com"})


class PresenceSignalTests(unittest.TestCase):
    def test_mutual_connections_and_recent_activity_become_signals(self):
        from taasflow_intent.models import LinkedInPresence

        p = person(
            "Jane Smith",
            linkedin=LinkedInPresence(mutual_connections=7, last_activity_at=ago(5)),
        )
        keys = {s.key for s in presence_signals(p, as_of=AS_OF)}
        self.assertEqual(keys, {"mutual_connections", "buyer_active_on_linkedin"})

    def test_a_dormant_profile_produces_no_activity_signal(self):
        from taasflow_intent.models import LinkedInPresence

        p = person("Quiet Person", linkedin=LinkedInPresence(last_activity_at=ago(200)))
        self.assertEqual(presence_signals(p, as_of=AS_OF), [])


# --------------------------------------------------------------------------
# Merge and sync
# --------------------------------------------------------------------------


class MergeTests(unittest.TestCase):
    def test_apollo_verifies_identity_and_linkedin_supplies_reachability(self):
        from taasflow_intent.models import LinkedInPresence

        linkedin = [
            person(
                "Jane Smith",
                verified_days_ago=None,
                linkedin=LinkedInPresence(connection_degree=2, mutual_connections=7),
            )
        ]
        apollo = [person("Jane Smith", verified_days_ago=0)]
        merged, notes = merge_people(linkedin, apollo, as_of=AS_OF)

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].employment_verified_at, AS_OF)
        self.assertEqual(merged[0].linkedin.connection_degree, 2)
        self.assertEqual(notes, [])

    def test_a_title_disagreement_is_recorded_and_apollo_wins(self):
        linkedin = [person("Jane Smith", "Head of Talent", verified_days_ago=None)]
        apollo = [person("Jane Smith", "VP Talent Acquisition", verified_days_ago=0)]
        merged, notes = merge_people(linkedin, apollo, as_of=AS_OF)
        self.assertEqual(merged[0].title, "VP Talent Acquisition")
        self.assertTrue(any("using Apollo" in n for n in notes))

    def test_someone_only_on_the_linkedin_list_stays_unverified(self):
        linkedin = [person("Ghost Lead", verified_days_ago=None)]
        merged, notes = merge_people(linkedin, [], as_of=AS_OF)
        self.assertIsNone(merged[0].employment_verified_at)
        self.assertTrue(any("not confirmed in Apollo" in n for n in notes))


class SyncTests(unittest.TestCase):
    def _client(self, budget, orgs=3):
        pages = {
            "/mixed_companies/search": {
                "organizations": [
                    {**ORG, "id": f"{i:024x}", "primary_domain": f"co{i}.com",
                     "num_jobs": 20 - i}
                    for i in range(orgs)
                ]
            }
        }

        def transport(method, url, payload):
            for path, response in pages.items():
                if path in url:
                    return response
            return {"organization_job_postings": POSTINGS}

        return ApolloClient(budget=budget, transport=transport)

    def test_stage_two_spends_only_on_prequalified_accounts(self):
        budget = CreditBudget(limit=10)
        result = sync_universe(
            self._client(budget),
            config=EngineConfig(),
            as_of=AS_OF,
            segment="series_a_c",
            search_filters={},
            snapshots=SnapshotStore(),
        )
        # 1 search page + 3 enrichments.
        self.assertEqual(budget.spent, 4)
        self.assertEqual(len(result.accounts), 3)

    def test_the_credit_ceiling_stops_enrichment_and_says_so(self):
        budget = CreditBudget(limit=2)  # 1 for search, 1 for a single company
        result = sync_universe(
            self._client(budget),
            config=EngineConfig(),
            as_of=AS_OF,
            segment="series_a_c",
            search_filters={},
            snapshots=SnapshotStore(),
        )
        self.assertEqual(len(result.accounts), 1)
        self.assertTrue(
            any("credit ceiling" in reason for _, reason in result.not_enriched)
        )

    def test_the_busiest_hiring_accounts_are_enriched_first(self):
        budget = CreditBudget(limit=2)
        result = sync_universe(
            self._client(budget),
            config=EngineConfig(),
            as_of=AS_OF,
            segment="series_a_c",
            search_filters={},
            snapshots=SnapshotStore(),
        )
        self.assertEqual(result.accounts[0].domain, "co0.com")  # 20 postings

    def test_quiet_companies_are_not_enriched_but_are_not_rejected_either(self):
        budget = CreditBudget(limit=10)
        client = self._client(budget)
        client.transport = lambda m, u, p: (
            {"organizations": [{**ORG, "primary_domain": "quiet.com", "num_jobs": 1}]}
            if "search" in u
            else {"organization_job_postings": []}
        )
        result = sync_universe(
            client,
            config=EngineConfig(),
            as_of=AS_OF,
            segment="series_a_c",
            search_filters={},
            snapshots=SnapshotStore(),
        )
        self.assertEqual(result.accounts, [])
        self.assertIn("below the gate", result.not_enriched[0][1])
        self.assertEqual(budget.spent, 1)  # the search only

    def test_the_sync_records_a_snapshot_pull_for_each_enriched_account(self):
        snapshots = SnapshotStore()
        sync_universe(
            self._client(CreditBudget(limit=10)),
            config=EngineConfig(),
            as_of=AS_OF,
            segment="series_a_c",
            search_filters={},
            snapshots=snapshots,
        )
        self.assertEqual(snapshots.for_account("co0.com").pulls, 1)


if __name__ == "__main__":
    unittest.main()
