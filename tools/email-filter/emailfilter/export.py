"""Merge both stages into one final answer per address.

Running the pipeline leaves results spread across four files: three buckets
from the filter stage and three more from SMTP. That is the right shape while
working, and the wrong shape when the question is "so what do I do with this
list". This collapses everything back into one row per original address with
a single verdict, plus the two derived files you actually feed to a mail
system: the addresses safe to send to, and the ones to suppress.

Every input row appears exactly once, because the filter stage's three
buckets partition the input.
"""

from __future__ import annotations

import csv
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .pipeline import open_text
from .verifycache import VerifyCache

# Final verdicts, in the order a person cares about them.
FINAL_DELIVERABLE = "deliverable"      # SMTP confirmed a mailbox
FINAL_UNDETERMINED = "undetermined"    # nobody could tell; worth paying to check
FINAL_UNVERIFIED = "unverified"        # passed the filter, SMTP never ran
FINAL_REVIEW = "review"                # probable typo, needs a human decision
FINAL_UNDELIVERABLE = "undeliverable"  # SMTP confirmed no mailbox
FINAL_REJECTED = "rejected"            # dropped by the filter stage

# Safe to send to.
MAILABLE = frozenset({FINAL_DELIVERABLE})
# Definitely do not send. Everything else is a judgement call.
SUPPRESS = frozenset({FINAL_UNDELIVERABLE, FINAL_REJECTED})

# SMTP outcomes that are not a verdict about the mailbox.
_UNDETERMINED_SMTP = frozenset(
    {"accept_all", "blocked", "temporary", "unknown", "skipped"}
)

EXPORT_COLUMNS = ("ef_final", "ef_final_reason")


@dataclass
class ExportStats:
    rows: int = 0
    finals: Counter = field(default_factory=Counter)
    mailable: int = 0
    suppressed: int = 0

    @property
    def actionable(self) -> int:
        """Rows where the pipeline reached a definite answer."""
        return self.finals[FINAL_DELIVERABLE] + self.finals[FINAL_UNDELIVERABLE]


def _final_for(bucket: str, smtp_status: str | None) -> tuple[str, str]:
    """Collapse a filter bucket plus an SMTP outcome into one verdict."""
    if bucket == "reject":
        return FINAL_REJECTED, "dropped before verification"
    if bucket == "review":
        return FINAL_REVIEW, "probable typo, needs a decision"

    # bucket == "verify": the filter kept it, so SMTP has the last word.
    if smtp_status is None:
        return FINAL_UNVERIFIED, "SMTP verification has not run on this address"
    if smtp_status == "deliverable":
        return FINAL_DELIVERABLE, "mail server accepted the recipient"
    if smtp_status == "undeliverable":
        return FINAL_UNDELIVERABLE, "mail server said no such mailbox"
    if smtp_status in _UNDETERMINED_SMTP:
        return FINAL_UNDETERMINED, f"SMTP inconclusive ({smtp_status})"
    return FINAL_UNDETERMINED, f"SMTP inconclusive ({smtp_status})"


def _bucket_files(filter_dir: Path) -> list[tuple[str, Path]]:
    return [
        ("verify", filter_dir / "verify.csv"),
        ("review", filter_dir / "review.csv"),
        ("reject", filter_dir / "rejected.csv"),
    ]


def export(
    filter_dir: Path,
    output: Path,
    *,
    verify_cache_path: Path | None = None,
    write_mailable: bool = True,
    write_suppression: bool = True,
) -> tuple[ExportStats, dict[str, Path]]:
    """Write the merged result, and optionally the two derived lists."""
    filter_dir = Path(filter_dir)
    present = [(b, p) for b, p in _bucket_files(filter_dir) if p.exists()]
    if not present:
        raise ValueError(
            f"{filter_dir} contains no filter output; run the filter stage first"
        )

    statuses: dict[str, str] = {}
    if verify_cache_path is not None and Path(verify_cache_path).exists():
        # Loaded in one go because the alternative is a SQLite round trip per
        # row, and this join runs across the whole input list.
        with VerifyCache(verify_cache_path) as cache:
            statuses = cache.statuses()

    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)

    with open_text(present[0][1]) as handle:
        header = next(csv.reader(handle), [])
    if not header:
        raise ValueError(f"{present[0][1]} has no header")

    try:
        email_index = header.index("ef_email")
        bucket_index = header.index("ef_bucket")
    except ValueError as exc:
        raise ValueError(
            f"{present[0][1]} is not filter output (missing ef_ columns)"
        ) from exc

    stats = ExportStats()
    paths: dict[str, Path] = {"final": output}

    main = open(output, "w", encoding="utf-8", newline="")
    writers = {"final": csv.writer(main)}
    handles = {"final": main}

    if write_mailable:
        path = output.with_name(output.stem + "-mailable.csv")
        handles["mailable"] = open(path, "w", encoding="utf-8", newline="")
        writers["mailable"] = csv.writer(handles["mailable"])
        paths["mailable"] = path
    if write_suppression:
        path = output.with_name(output.stem + "-suppress.csv")
        handles["suppress"] = open(path, "w", encoding="utf-8", newline="")
        writers["suppress"] = csv.writer(handles["suppress"])
        paths["suppress"] = path

    out_header = list(header) + list(EXPORT_COLUMNS)
    try:
        for writer in writers.values():
            writer.writerow(out_header)

        for bucket, path in present:
            with open_text(path) as handle:
                reader = csv.reader(handle)
                next(reader, None)  # header
                for row in reader:
                    email = row[email_index] if email_index < len(row) else ""
                    # Trust the file's own bucket column when present; the
                    # filename is only a fallback.
                    row_bucket = (
                        row[bucket_index] if bucket_index < len(row) else bucket
                    ) or bucket
                    final, reason = _final_for(
                        row_bucket, statuses.get(email) if email else None
                    )

                    padded = list(row)
                    if len(padded) < len(header):
                        padded += [""] * (len(header) - len(padded))
                    out_row = padded + [final, reason]

                    writers["final"].writerow(out_row)
                    stats.rows += 1
                    stats.finals[final] += 1

                    if final in MAILABLE and "mailable" in writers:
                        writers["mailable"].writerow(out_row)
                        stats.mailable += 1
                    if final in SUPPRESS and "suppress" in writers:
                        writers["suppress"].writerow(out_row)
                        stats.suppressed += 1
    finally:
        for handle in handles.values():
            handle.close()

    return stats, paths


def render(stats: ExportStats, paths: dict[str, Path]) -> str:
    order = (
        FINAL_DELIVERABLE,
        FINAL_UNDETERMINED,
        FINAL_UNVERIFIED,
        FINAL_REVIEW,
        FINAL_UNDELIVERABLE,
        FINAL_REJECTED,
    )
    meaning = {
        FINAL_DELIVERABLE: "mail these",
        FINAL_UNDETERMINED: "send to a vendor, or accept the risk",
        FINAL_UNVERIFIED: "run the SMTP stage to resolve",
        FINAL_REVIEW: "probable typos, needs a decision",
        FINAL_UNDELIVERABLE: "suppress",
        FINAL_REJECTED: "suppress",
    }

    lines = ["", f"Final export — {stats.rows:,} rows", "=" * 58, ""]
    width = max(len(k) for k in order)
    for key in order:
        count = stats.finals.get(key, 0)
        share = (count / stats.rows * 100) if stats.rows else 0.0
        lines.append(
            f"  {key:<{width}}  {count:>12,}  {share:5.1f}%   {meaning[key]}"
        )
    lines.append("")
    lines.append(f"  {stats.actionable:,} of {stats.rows:,} rows have a definite answer.")
    lines.append("")
    for name, path in paths.items():
        lines.append(f"  {name:<10} {path}")
    lines.append("")
    return "\n".join(lines)
