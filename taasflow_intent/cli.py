"""Command line entry point for the TaaSFlow Buyer Intent Queue.

    python -m taasflow_intent run --accounts data/sample_accounts.json --dry-run
    python -m taasflow_intent card --accounts data/sample_accounts.json --domain acme.io
    python -m taasflow_intent feedback --domain acme.io --outcome approved
    python -m taasflow_intent metrics
    python -m taasflow_intent recalibrate
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from taasflow_intent.config import SCORING_PROFILES, EngineConfig
from taasflow_intent.delivery import TeamsDelivery, build_card
from taasflow_intent.feedback import (
    FeedbackEvent,
    FeedbackStore,
    Outcome,
    compute_metrics,
    metrics_by_segment,
    recalibrate_intent_weights,
)
from taasflow_intent.loader import load_accounts
from taasflow_intent.pipeline import run_cycle
from taasflow_intent.snapshots import SnapshotStore
from taasflow_intent.store import HistoryStore


DEFAULT_FEEDBACK_PATH = Path("data/feedback.jsonl")
DEFAULT_HISTORY_PATH = Path("data/history.json")
DEFAULT_SNAPSHOT_PATH = Path("data/job_snapshots.json")


def _config(args: argparse.Namespace) -> EngineConfig:
    config = EngineConfig.load(args.config) if args.config else EngineConfig()
    profile = getattr(args, "profile", None)
    if profile:
        config.profile = profile
        config.intent_weights = dict(SCORING_PROFILES[profile])
    return config


def _as_of(args: argparse.Namespace) -> date:
    return date.fromisoformat(args.as_of) if args.as_of else date.today()


def cmd_run(args: argparse.Namespace) -> int:
    config = _config(args)
    if args.max_leads:
        config.delivery.max_leads = args.max_leads
    if args.no_manual_review:
        config.delivery.manual_review_all = False

    as_of = _as_of(args)
    accounts = load_accounts(args.accounts)
    history = HistoryStore.load(args.history) if args.history else None
    snapshots = (
        SnapshotStore.load(args.snapshots) if getattr(args, "snapshots", None) else None
    )
    result = run_cycle(
        accounts, config, as_of=as_of, history=history, snapshots=snapshots
    )

    print(f"TaaSFlow Buyer Intent Queue — {as_of.isoformat()}")
    print(result.summary())
    print()

    for scored in result.delivered:
        dossier = result.dossiers[scored.account.domain]
        buyer = dossier.buyer_name or "no buyer"
        print(
            f"  Tier {dossier.tier}  {dossier.company_name} ({dossier.company_domain})"
            f"  fit {dossier.fit_score} / intent {dossier.intent_score} / "
            f"confidence {dossier.confidence_score}  → {buyer}"
        )
        for line in dossier.why_now[:4]:
            print(f"      · {line}")

    if args.verbose:
        for label, bucket in (
            ("REVIEW", result.review),
            ("BELOW THRESHOLD", result.below_threshold),
            ("REJECTED", result.rejected),
        ):
            for scored in bucket:
                reasons = [d.reason for d in scored.disqualifications] or scored.validation_notes
                print(
                    f"  [{label}] {scored.account.domain}: "
                    + ("; ".join(reasons[:3]) or "no reason recorded")
                )
        for scored, reason in result.suppressed:
            print(f"  [SUPPRESSED] {scored.account.domain}: {reason}")

    if not result.delivered:
        print("\nNothing cleared the thresholds this cycle. No leads were manufactured.")

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(
            json.dumps(
                {d: dossier.to_dict() for d, dossier in result.dossiers.items()},
                indent=2,
                default=str,
            )
        )
        print(f"\nDossiers written to {args.out}")

    if args.deliver or args.dry_run:
        delivery = TeamsDelivery(
            webhook_url=args.webhook or config.delivery.webhook_url,
            dry_run=args.dry_run or not (args.webhook or config.delivery.webhook_url),
        )
        sent = delivery.send_cycle(result, config)
        target = "dry run" if delivery.dry_run else delivery.webhook_url
        print(f"\nDelivered {sent} card(s) ({target}).")
        if delivery.dry_run and args.print_payload:
            print(json.dumps(delivery.sent, indent=2))

    if history is not None:
        for scored in result.delivered:
            history.record_delivery(scored, as_of=as_of)
        history.save()

    return 0


def cmd_card(args: argparse.Namespace) -> int:
    config = _config(args)
    as_of = _as_of(args)
    accounts = load_accounts(args.accounts)
    result = run_cycle(accounts, config, as_of=as_of)
    dossier = result.dossiers.get(args.domain)
    if dossier is None:
        print(f"{args.domain} was not delivered this cycle.", file=sys.stderr)
        return 1
    thresholds = config.thresholds_for(dossier.segment_key)
    card = build_card(
        dossier,
        thresholds=(thresholds.fit, thresholds.intent, thresholds.confidence),
        requires_manual_review=result.requires_manual_review,
    )
    print(json.dumps(card, indent=2))
    return 0


def cmd_feedback(args: argparse.Namespace) -> int:
    store = FeedbackStore.load(args.feedback)
    history = HistoryStore.load(args.history)
    delivered = history.records.get(args.domain)

    # The scores behind the lead come from the delivery record, so the outcome
    # can be attributed to the factors that actually produced it.
    event = FeedbackEvent(
        domain=args.domain,
        outcome=Outcome(args.outcome),
        occurred_on=_as_of(args),
        segment=args.segment or (delivered.segment if delivered else ""),
        buyer_linkedin_url=args.buyer
        or (delivered.buyer_linkedin_url if delivered else ""),
        intent=delivered.intent if delivered else 0,
        factor_points=dict(delivered.factor_points) if delivered else {},
        note=args.note or "",
    )
    store.record(event)

    if history.record_outcome(args.domain, event.outcome, on=event.occurred_on):
        history.save()
    elif delivered is None:
        print(
            f"note: {args.domain} has no delivery record; the outcome was logged "
            "without factor attribution.",
            file=sys.stderr,
        )
    print(f"Recorded {event.outcome.value} for {event.domain}.")
    return 0


def cmd_metrics(args: argparse.Namespace) -> int:
    store = FeedbackStore.load(args.feedback)
    overall = compute_metrics(store.events)
    print(json.dumps(overall.to_dict(), indent=2))
    off = overall.off_target()
    if off:
        print("\nOff target:")
        for name, (actual, target) in off.items():
            print(f"  {name}: {actual:.0%} vs {target:.0%} goal")
    if args.by_segment:
        print("\nBy segment:")
        for segment, metrics in metrics_by_segment(store.events).items():
            print(f"  {segment}: {json.dumps(metrics.to_dict())}")
    return 0


def cmd_recalibrate(args: argparse.Namespace) -> int:
    config = _config(args)
    store = FeedbackStore.load(args.feedback)
    weights, rationale = recalibrate_intent_weights(
        store.events, config.intent_weights, min_sample=args.min_sample
    )
    print(rationale)
    print(json.dumps(weights, indent=2))
    if args.write and weights != config.intent_weights:
        config.intent_weights = weights
        config.save(args.write)
        print(f"Written to {args.write}")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    """Pull Apollo + LinkedIn into an accounts file, under a credit ceiling."""
    import os

    from taasflow_intent.snapshots import SnapshotStore
    from taasflow_intent.sources import ApolloClient, CreditBudget, sync_universe
    from taasflow_intent.sources.linkedin import (
        ingest_activity,
        parse_activity_file,
        parse_lead_list,
    )

    config = _config(args)
    as_of = _as_of(args)

    linkedin_people = []
    if args.leads:
        linkedin_people = parse_lead_list(
            Path(args.leads).read_text(), observed_on=as_of
        )
    activity = None
    if args.activity:
        activity = ingest_activity(parse_activity_file(args.activity))

    budget = CreditBudget(limit=args.max_credits or config.sync.max_credits_per_cycle)
    api_key = args.api_key or os.environ.get("APOLLO_API_KEY", "")
    if not api_key and not args.dry_run:
        print(
            "No Apollo API key (--api-key or APOLLO_API_KEY). Re-run with "
            "--dry-run to build accounts from the LinkedIn side only.",
            file=sys.stderr,
        )
        return 2

    snapshots = SnapshotStore.load(args.snapshots)
    client = ApolloClient(api_key=api_key, budget=budget)

    filters: dict[str, object] = {
        "organization_num_jobs_range": {"min": args.min_jobs or config.sync.min_jobs_gate},
    }
    if args.locations:
        filters["organization_locations"] = args.locations.split(",")
    if args.employee_range:
        filters["organization_num_employees_ranges"] = [args.employee_range]

    if args.dry_run:
        print("Dry run — no Apollo calls made.")
        print(f"Would search with: {json.dumps(filters)}")
        print(
            f"Credit ceiling: {budget.limit} "
            f"(1 per search page of ~100 companies, 1 per enriched company)"
        )
        print(f"LinkedIn leads parsed: {len(linkedin_people)}")
        if activity:
            print(
                f"LinkedIn activity: {len(activity.signals)} signals, "
                f"{len(activity.unclassified)} unclassified, "
                f"{len(activity.dropped)} dropped"
            )
        return 0

    result = sync_universe(
        client,
        config=config,
        as_of=as_of,
        segment=args.segment,
        search_filters=filters,
        snapshots=snapshots,
        linkedin_people=linkedin_people,
        activity=activity,
        max_pages=args.pages or config.sync.search_pages,
    )
    snapshots.save()

    print(result.summary())
    for note in result.notes:
        print(f"  {note}")
    for domain, reason in result.not_enriched[:20]:
        print(f"  [not enriched] {domain}: {reason}")

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(
            json.dumps(
                {
                    "as_of": as_of.isoformat(),
                    "accounts": [_account_to_dict(a) for a in result.accounts],
                },
                indent=2,
            )
        )
        print(f"\nWrote {len(result.accounts)} accounts to {args.out}")
    return 0


def cmd_engage(args: argparse.Namespace) -> int:
    """The MVP: LinkedIn brand engagement in, ranked Teams cards out.

    Costs no Apollo credits. Optionally reads job snapshots collected by
    ``sync`` so that engagement leads can carry hiring evidence when we happen
    to have it.
    """
    from taasflow_intent.sources import engagement_universe
    from taasflow_intent.sources.linkedin import (
        ingest_engagement,
        parse_engagement_file,
        parse_lead_list,
    )

    config = _config(args)
    if not args.profile:  # the MVP's natural default
        config.profile = "linkedin_only"
        config.intent_weights = dict(SCORING_PROFILES["linkedin_only"])
    as_of = _as_of(args)

    records = parse_engagement_file(args.engagement)
    ingest = ingest_engagement(records, as_of=as_of)
    lead_people = (
        parse_lead_list(Path(args.leads).read_text(), observed_on=as_of)
        if args.leads
        else []
    )
    snapshots = (
        SnapshotStore.load(args.snapshots) if getattr(args, "snapshots", None) else None
    )

    accounts = engagement_universe(
        ingest,
        segment=args.segment,
        as_of=as_of,
        snapshots=snapshots,
        lead_people=lead_people,
    )
    history = HistoryStore.load(args.history) if args.history else None
    result = run_cycle(
        accounts, config, as_of=as_of, history=history, snapshots=snapshots
    )

    print(f"TaaSFlow Buyer Intent Queue — engagement lane — {as_of.isoformat()}")
    print(
        f"{len(records)} engagements from {len(ingest.engaged_urls)} people "
        f"across {len(ingest.by_domain)} companies"
    )
    print(result.summary())
    print()

    for scored in result.delivered:
        dossier = result.dossiers[scored.account.domain]
        print(
            f"  Tier {dossier.tier}  {dossier.company_name}  "
            f"fit {dossier.fit_score} / intent {dossier.intent_score} / "
            f"confidence {dossier.confidence_score}  → {dossier.buyer_name}"
            f" ({dossier.buyer_title})"
        )
        for line in dossier.why_now[:3]:
            print(f"      · {line}")
        if dossier.buyer_opening_move:
            print(f"      → {dossier.buyer_opening_move}")

    if args.verbose:
        for label, bucket in (
            ("REVIEW", result.review),
            ("BELOW THRESHOLD", result.below_threshold),
            ("REJECTED", result.rejected),
        ):
            for scored in bucket:
                reasons = [
                    d.reason for d in scored.disqualifications
                ] or scored.validation_notes
                print(f"  [{label}] {scored.account.domain}: {'; '.join(reasons[:2])}")
        for note in ingest.dropped:
            print(f"  [dropped] {note}")

    if not result.delivered:
        print("\nNo engagement cleared the thresholds this cycle.")

    if args.deliver or args.dry_run:
        delivery = TeamsDelivery(
            webhook_url=args.webhook or config.delivery.webhook_url,
            dry_run=args.dry_run or not (args.webhook or config.delivery.webhook_url),
        )
        sent = delivery.send_cycle(result, config)
        print(f"\nDelivered {sent} card(s).")

    if history is not None:
        for scored in result.delivered:
            history.record_delivery(scored, as_of=as_of)
        history.save()
    return 0


def _account_to_dict(account) -> dict:
    """Serialise a synced account back into the loader's input shape."""

    def evidence(items):
        return [
            {
                "source": e.source.value,
                "url": e.url,
                "observed_at": e.observed_at.isoformat(),
                "snippet": e.snippet,
                "claim": e.claim.value,
                **({"event_key": e.event_key} if e.event_key else {}),
                **({"contradicts": True} if e.contradicts else {}),
            }
            for e in items
        ]

    company = account.company
    return {
        "segment": account.segment,
        "company": {
            "domain": company.domain,
            "name": company.name,
            "employee_count": company.employee_count,
            "stage": company.stage,
            "industry": company.industry,
            "countries": list(company.countries),
            "internal_recruiters": company.internal_recruiters,
            "ats": company.ats,
            "domain_match_confidence": company.domain_match_confidence,
            "evidence": evidence(company.evidence),
        },
        "openings": [
            {
                "title": j.title,
                "source": j.source.value,
                "url": j.url,
                "first_seen": j.first_seen.isoformat(),
                "last_seen": j.last_seen.isoformat(),
                "location": j.location,
                "country": j.country,
                "department": j.department,
                "requisition_id": j.requisition_id,
                "apply_status": j.apply_status.value,
                "repost_count": j.repost_count,
                "skill_family": j.skill_family,
            }
            for j in account.openings
        ],
        "signals": [
            {
                "key": s.key,
                "observed_at": s.observed_at.isoformat(),
                "note": s.note,
                **({"event_key": s.event_key} if s.event_key else {}),
                **(
                    {"person_linkedin_url": s.person_linkedin_url}
                    if s.person_linkedin_url
                    else {}
                ),
                "evidence": evidence(s.evidence),
            }
            for s in account.signals
        ],
        "people": [
            {
                "name": p.name,
                "linkedin_url": p.linkedin_url,
                "title": p.title,
                "company_domain": p.company_domain,
                "employment_verified_at": (
                    p.employment_verified_at.isoformat()
                    if p.employment_verified_at
                    else None
                ),
                "apollo_id": p.apollo_id,
                "activity_score": p.activity_score,
                "linkedin": {
                    "connection_degree": p.linkedin.connection_degree,
                    "mutual_connections": p.linkedin.mutual_connections,
                    "open_profile": p.linkedin.open_profile,
                    "last_activity_at": (
                        p.linkedin.last_activity_at.isoformat()
                        if p.linkedin.last_activity_at
                        else None
                    ),
                    "posts_last_90d": p.linkedin.posts_last_90d,
                    "headline": p.linkedin.headline,
                    "recent_post_url": p.linkedin.recent_post_url,
                    "recent_post_summary": p.linkedin.recent_post_summary,
                },
                "evidence": evidence(p.evidence),
            }
            for p in account.people
        ],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="taasflow_intent", description="TaaSFlow Buyer Intent Queue"
    )
    parser.add_argument("--config", help="path to an engine config JSON file")
    parser.add_argument("--as-of", help="evaluate as of this ISO date (default: today)")
    parser.add_argument(
        "--profile",
        choices=sorted(SCORING_PROFILES),
        help="intent-weight profile (default: whatever the config says)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    engage = sub.add_parser(
        "engage", help="MVP: LinkedIn brand engagement in, Teams cards out"
    )
    engage.add_argument(
        "--engagement", required=True, help="engagement log (CSV or JSON)"
    )
    engage.add_argument("--leads", help="optional Sales Navigator lead-list CSV")
    engage.add_argument("--segment", default="series_a_c")
    engage.add_argument("--snapshots", default=str(DEFAULT_SNAPSHOT_PATH))
    engage.add_argument("--history", default=str(DEFAULT_HISTORY_PATH))
    engage.add_argument("--webhook", help="Power Automate / Teams webhook URL")
    engage.add_argument("--deliver", action="store_true")
    engage.add_argument("--dry-run", action="store_true")
    engage.add_argument("--verbose", "-v", action="store_true")
    engage.set_defaults(func=cmd_engage)

    sync = sub.add_parser("sync", help="pull Apollo + LinkedIn into an accounts file")
    sync.add_argument("--segment", default="series_a_c")
    sync.add_argument("--leads", help="Sales Navigator lead-list CSV export")
    sync.add_argument("--activity", help="LinkedIn activity log (CSV or JSON)")
    sync.add_argument("--snapshots", default=str(DEFAULT_SNAPSHOT_PATH))
    sync.add_argument("--out", help="write the account universe here")
    sync.add_argument("--api-key", help="Apollo API key (or set APOLLO_API_KEY)")
    sync.add_argument("--max-credits", type=int, help="hard ceiling on Apollo credits")
    sync.add_argument("--min-jobs", type=int, help="active postings needed to enrich")
    sync.add_argument("--pages", type=int, help="company-search pages to sweep")
    sync.add_argument("--locations", help="comma-separated Apollo HQ locations")
    sync.add_argument("--employee-range", help="e.g. '51,200'")
    sync.add_argument(
        "--dry-run", action="store_true", help="plan the sync, spend nothing"
    )
    sync.set_defaults(func=cmd_sync)

    run = sub.add_parser("run", help="evaluate accounts and optionally deliver")
    run.add_argument("--accounts", required=True, help="accounts JSON file")
    run.add_argument("--history", default=str(DEFAULT_HISTORY_PATH))
    run.add_argument("--snapshots", default=str(DEFAULT_SNAPSHOT_PATH))
    run.add_argument("--out", help="write dossiers to this JSON file")
    run.add_argument("--webhook", help="Power Automate / Teams webhook URL")
    run.add_argument("--deliver", action="store_true", help="post to Teams")
    run.add_argument("--dry-run", action="store_true", help="build cards, send nothing")
    run.add_argument("--print-payload", action="store_true")
    run.add_argument("--max-leads", type=int, help="override the delivery cap")
    run.add_argument("--no-manual-review", action="store_true")
    run.add_argument("--verbose", "-v", action="store_true")
    run.set_defaults(func=cmd_run)

    card = sub.add_parser("card", help="print the Adaptive Card for one account")
    card.add_argument("--accounts", required=True)
    card.add_argument("--domain", required=True)
    card.set_defaults(func=cmd_card)

    fb = sub.add_parser("feedback", help="record a leadership or CRM outcome")
    fb.add_argument("--domain", required=True)
    fb.add_argument(
        "--outcome", required=True, choices=[o.value for o in Outcome]
    )
    fb.add_argument("--segment")
    fb.add_argument("--buyer")
    fb.add_argument("--note")
    fb.add_argument("--feedback", default=str(DEFAULT_FEEDBACK_PATH))
    fb.add_argument("--history", default=str(DEFAULT_HISTORY_PATH))
    fb.set_defaults(func=cmd_feedback)

    metrics = sub.add_parser("metrics", help="quality metrics from recorded feedback")
    metrics.add_argument("--feedback", default=str(DEFAULT_FEEDBACK_PATH))
    metrics.add_argument("--by-segment", action="store_true")
    metrics.set_defaults(func=cmd_metrics)

    recal = sub.add_parser("recalibrate", help="propose new intent weights")
    recal.add_argument("--feedback", default=str(DEFAULT_FEEDBACK_PATH))
    recal.add_argument("--min-sample", type=int, default=100)
    recal.add_argument("--write", help="write the updated config to this path")
    recal.set_defaults(func=cmd_recalibrate)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
