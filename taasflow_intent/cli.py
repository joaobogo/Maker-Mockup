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

from taasflow_intent.config import EngineConfig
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
from taasflow_intent.store import HistoryStore


DEFAULT_FEEDBACK_PATH = Path("data/feedback.jsonl")
DEFAULT_HISTORY_PATH = Path("data/history.json")


def _config(args: argparse.Namespace) -> EngineConfig:
    return EngineConfig.load(args.config) if args.config else EngineConfig()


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
    result = run_cycle(accounts, config, as_of=as_of, history=history)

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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="taasflow_intent", description="TaaSFlow Buyer Intent Queue"
    )
    parser.add_argument("--config", help="path to an engine config JSON file")
    parser.add_argument("--as-of", help="evaluate as of this ISO date (default: today)")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="evaluate accounts and optionally deliver")
    run.add_argument("--accounts", required=True, help="accounts JSON file")
    run.add_argument("--history", default=str(DEFAULT_HISTORY_PATH))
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
