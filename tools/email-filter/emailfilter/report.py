"""Funnel report and vendor-cost model for a completed run."""

from __future__ import annotations

import json
from pathlib import Path

from .pipeline import RunStats
from .scoring import Policy


def _pct(part: int, whole: int) -> float:
    return (part / whole * 100.0) if whole else 0.0


def _money(amount: float) -> str:
    return f"${amount:,.2f}"


def _duration(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:,.1f}s"
    if seconds < 5400:
        return f"{seconds / 60:,.1f}m"
    return f"{seconds / 3600:,.2f}h"


def cost_model(stats: RunStats, price_per_email: float) -> dict:
    """What the prefilter saved against sending the raw list to a vendor."""
    baseline = stats.total_rows * price_per_email
    actual = stats.kept * price_per_email
    # Values are left unrounded: this dict is consumed as data as well as
    # rendered, and rounding money to cents here throws away real precision
    # on small runs. Rounding happens at display time.
    return {
        "price_per_email": price_per_email,
        "emails_before_filter": stats.total_rows,
        "emails_after_filter": stats.kept,
        "cost_without_filter": baseline,
        "cost_with_filter": actual,
        "savings": baseline - actual,
        "savings_pct": ((baseline - actual) / baseline * 100.0) if baseline else 0.0,
    }


def build_json(stats: RunStats, policy: Policy, price_per_email: float) -> dict:
    return {
        "totals": {
            "rows_read": stats.total_rows,
            "malformed_rows": stats.malformed_rows,
            "syntax_valid": stats.syntax_valid,
            "syntax_invalid": stats.syntax_invalid,
            "duplicates": stats.duplicates,
            "unique_domains": stats.unique_domains,
            "domains_resolved_this_run": stats.domains_resolved_now,
            "domains_served_from_cache": stats.domains_from_cache,
        },
        "buckets": dict(stats.buckets),
        "reasons": dict(stats.reasons.most_common()),
        "syntax_failures": dict(stats.syntax_reasons.most_common()),
        "domain_statuses": dict(stats.domain_statuses.most_common()),
        "flags": dict(stats.flags.most_common()),
        "score_histogram": {str(k): v for k, v in sorted(stats.score_histogram.items())},
        "timings_seconds": {
            "scan": round(stats.seconds_scan, 2),
            "dns": round(stats.seconds_dns, 2),
            "write": round(stats.seconds_write, 2),
            "total": round(stats.seconds_total, 2),
        },
        "policy": {
            "reject_below": policy.reject_below,
            "drop_disposable": policy.drop_disposable,
            "drop_role": policy.drop_role,
            "drop_free": policy.drop_free,
            "drop_unknown": policy.drop_unknown,
            "review_typos": policy.review_typos,
        },
        "cost_model": cost_model(stats, price_per_email),
    }


def build_markdown(stats: RunStats, policy: Policy, price_per_email: float) -> str:
    total = stats.total_rows
    costs = cost_model(stats, price_per_email)
    lines: list[str] = []

    lines.append("# Email prefilter report")
    lines.append("")
    lines.append(f"Processed **{total:,} rows** in **{_duration(stats.seconds_total)}**.")
    lines.append("")

    lines.append("## Funnel")
    lines.append("")
    lines.append("| Stage | Rows | Share |")
    lines.append("| --- | ---: | ---: |")
    lines.append(f"| Rows read | {total:,} | 100.0% |")
    lines.append(
        f"| Failed syntax | {stats.syntax_invalid:,} | "
        f"{_pct(stats.syntax_invalid, total):.1f}% |"
    )
    lines.append(
        f"| Duplicates removed | {stats.duplicates:,} | "
        f"{_pct(stats.duplicates, total):.1f}% |"
    )
    lines.append(
        f"| Rejected on domain or policy | "
        f"{stats.rejected - stats.syntax_invalid - stats.duplicates:,} | "
        f"{_pct(stats.rejected - stats.syntax_invalid - stats.duplicates, total):.1f}% |"
    )
    lines.append(
        f"| **Sent to vendor (verify.csv)** | **{stats.kept:,}** | "
        f"**{_pct(stats.kept, total):.1f}%** |"
    )
    lines.append(
        f"| Held for review (review.csv) | {stats.review:,} | "
        f"{_pct(stats.review, total):.1f}% |"
    )
    lines.append("")
    lines.append(
        f"**Filtered out: {_pct(stats.rejected + stats.review, total):.1f}%** of the "
        f"input never reaches paid verification."
    )
    lines.append("")

    lines.append("## Cost")
    lines.append("")
    lines.append(f"At {_money(price_per_email)} per verified address:")
    lines.append("")
    lines.append("| | Emails | Cost |")
    lines.append("| --- | ---: | ---: |")
    lines.append(
        f"| Raw list straight to vendor | {total:,} | "
        f"{_money(costs['cost_without_filter'])} |"
    )
    lines.append(
        f"| After this prefilter | {stats.kept:,} | "
        f"{_money(costs['cost_with_filter'])} |"
    )
    lines.append(f"| **Saved** | | **{_money(costs['savings'])}** |")
    lines.append("")

    if stats.syntax_reasons:
        lines.append("## Why addresses failed syntax")
        lines.append("")
        lines.append("| Reason | Rows |")
        lines.append("| --- | ---: |")
        for reason, count in stats.syntax_reasons.most_common(15):
            lines.append(f"| `{reason}` | {count:,} |")
        lines.append("")

    if stats.domain_statuses:
        lines.append("## Domain outcomes")
        lines.append("")
        lines.append("| Status | Addresses | Share of valid syntax |")
        lines.append("| --- | ---: | ---: |")
        for status, count in stats.domain_statuses.most_common():
            lines.append(
                f"| `{status}` | {count:,} | {_pct(count, stats.syntax_valid):.1f}% |"
            )
        lines.append("")
        lines.append(
            f"Distinct domains: {stats.unique_domains:,} "
            f"({stats.domains_resolved_now:,} resolved this run, "
            f"{stats.domains_from_cache:,} from cache)."
        )
        lines.append("")

    if stats.flags:
        lines.append("## Flags")
        lines.append("")
        lines.append("| Flag | Addresses |")
        lines.append("| --- | ---: |")
        for flag, count in stats.flags.most_common():
            lines.append(f"| `{flag}` | {count:,} |")
        lines.append("")

    if stats.reasons:
        lines.append("## Routing reasons")
        lines.append("")
        lines.append("| Reason | Rows |")
        lines.append("| --- | ---: |")
        for reason, count in stats.reasons.most_common(20):
            lines.append(f"| `{reason}` | {count:,} |")
        lines.append("")

    lines.append("## Timing")
    lines.append("")
    lines.append(f"- Scan: {_duration(stats.seconds_scan)}")
    lines.append(f"- DNS: {_duration(stats.seconds_dns)}")
    lines.append(f"- Write: {_duration(stats.seconds_write)}")
    lines.append("")

    lines.append("## What this does not tell you")
    lines.append("")
    lines.append(
        "Every address in `verify.csv` has valid syntax and sits on a domain "
        "that can receive mail. Whether the specific mailbox exists is not "
        "established here, because that needs an SMTP conversation. Treat the "
        "score as a filter, not as a deliverability guarantee."
    )
    lines.append("")

    return "\n".join(lines)


def smtp_cost_model(stats, price_per_email: float) -> dict:
    """What is left to buy after SMTP has answered what it can."""
    total = stats.addresses_done
    resolved = stats.statuses.get("deliverable", 0) + stats.statuses.get(
        "undeliverable", 0
    )
    undetermined = total - resolved
    return {
        "addresses_probed": total,
        "answered_by_smtp": resolved,
        "still_undetermined": undetermined,
        "cost_without_smtp": total * price_per_email,
        "cost_after_smtp": undetermined * price_per_email,
        "savings": (total - undetermined) * price_per_email,
    }


def build_smtp_markdown(stats, price_per_email: float) -> str:
    total = stats.addresses_done
    costs = smtp_cost_model(stats, price_per_email)
    lines: list[str] = []

    lines.append("# SMTP verification report")
    lines.append("")
    lines.append(
        f"Probed **{total:,} addresses** across **{stats.domains_done:,} domains** "
        f"in **{_duration(stats.seconds)}**, over {stats.sessions_opened:,} sessions."
    )
    lines.append("")

    lines.append("## Outcomes")
    lines.append("")
    lines.append("| Status | Addresses | Share | Meaning |")
    lines.append("| --- | ---: | ---: | --- |")
    meanings = {
        "deliverable": "server accepted the recipient",
        "undeliverable": "server said no such mailbox",
        "accept_all": "domain accepts everything; SMTP cannot tell",
        "skipped": "provider policy makes probing uninformative",
        "blocked": "server refused us, not the recipient",
        "temporary": "greylisted or throttled; retry later",
        "unknown": "no usable answer",
    }
    for status, count in stats.statuses.most_common():
        lines.append(
            f"| `{status}` | {count:,} | {_pct(count, total):.1f}% | "
            f"{meanings.get(status, '')} |"
        )
    lines.append("")
    if stats.catch_all_domains:
        lines.append(
            f"{stats.catch_all_domains:,} domains were catch-all and could not be "
            "verified by SMTP at all."
        )
        lines.append("")

    lines.append("## What is left to buy")
    lines.append("")
    lines.append(f"At {_money(price_per_email)} per verified address:")
    lines.append("")
    lines.append("| | Addresses | Cost |")
    lines.append("| --- | ---: | ---: |")
    lines.append(
        f"| Before SMTP | {total:,} | {_money(costs['cost_without_smtp'])} |"
    )
    lines.append(
        f"| Still undetermined after SMTP | {costs['still_undetermined']:,} | "
        f"{_money(costs['cost_after_smtp'])} |"
    )
    lines.append(f"| **Saved** | | **{_money(costs['savings'])}** |")
    lines.append("")

    lines.append("## Reading these results")
    lines.append("")
    lines.append(
        "`deliverable` means the receiving server accepted the recipient in a "
        "live SMTP session, on a domain that was first confirmed to reject a "
        "random address. That is the strongest signal available short of "
        "sending mail."
    )
    lines.append("")
    lines.append(
        "Everything outside `deliverable` and `undeliverable` is undetermined, "
        "not bad. `blocked` and `temporary` are facts about the connection, not "
        "about the mailbox, and `accept_all` means the domain answers yes to "
        "everyone. Those are the addresses still worth paying a vendor for."
    )
    lines.append("")
    return "\n".join(lines)


def write_smtp_reports(output_dir: Path, stats, price_per_email: float) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "smtp-report.json"
    md_path = output_dir / "smtp-report.md"
    payload = {
        "domains": stats.domains_done,
        "addresses": stats.addresses_done,
        "sessions": stats.sessions_opened,
        "catch_all_domains": stats.catch_all_domains,
        "statuses": dict(stats.statuses.most_common()),
        "seconds": round(stats.seconds, 2),
        "cost_model": smtp_cost_model(stats, price_per_email),
    }
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    md_path.write_text(build_smtp_markdown(stats, price_per_email), encoding="utf-8")
    return json_path, md_path


def write_reports(
    output_dir: Path, stats: RunStats, policy: Policy, price_per_email: float
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "report.json"
    md_path = output_dir / "report.md"
    json_path.write_text(
        json.dumps(build_json(stats, policy, price_per_email), indent=2),
        encoding="utf-8",
    )
    md_path.write_text(build_markdown(stats, policy, price_per_email), encoding="utf-8")
    return json_path, md_path
