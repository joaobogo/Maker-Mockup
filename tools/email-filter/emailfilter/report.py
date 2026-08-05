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
