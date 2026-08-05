"""Streaming orchestration: CSV in, routed CSVs plus a report out.

The file is read twice and never held in memory. Pass one establishes the
syntax verdict for every row and collects the distinct domains; the DNS
stage resolves only those domains; pass two re-reads the input, joins
against the resolved domains and writes each row to its bucket.

Reading twice is a deliberate trade. Syntax validation is pure CPU and costs
roughly a minute across ten million rows, whereas staging the intermediate
result to disk would cost gigabytes and a second serialisation pass. The
validator is deterministic, so the second pass reproduces the first exactly.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import shutil
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Sequence, TextIO

from . import classify as classify_mod
from . import syntax as syntax_mod
from .domaincache import DomainCache
from .resolve import (
    STATUS_UNKNOWN,
    Throughput,
    resolve_domains_sync,
)
from .scoring import (
    BUCKET_REJECT,
    BUCKET_REVIEW,
    BUCKET_VERIFY,
    Policy,
    duplicate_verdict,
    score_address,
)

# Column names that mean "the email address", in preference order.
EMAIL_COLUMN_HINTS = (
    "email",
    "email_address",
    "emailaddress",
    "e-mail",
    "e_mail",
    "mail",
    "work_email",
    "work email",
    "business_email",
    "primary_email",
    "contact_email",
    "email1",
    "personal_email",
)

OUTPUT_COLUMNS = (
    "ef_email",
    "ef_score",
    "ef_bucket",
    "ef_reason",
    "ef_flags",
    "ef_domain_status",
    "ef_suggested_domain",
)

csv.field_size_limit(min(sys.maxsize, 2**31 - 1))


@dataclass
class RunConfig:
    input_path: Path
    output_dir: Path
    cache_path: Path
    email_column: str | None = None
    delimiter: str | None = None
    has_header: bool = True
    dedupe: bool = True
    aggressive_dedupe: bool = False
    detect_typos: bool = True
    sort_by_score: bool = False
    policy: Policy = field(default_factory=Policy)
    concurrency: int = 50
    resolvers: Sequence[str] = ()
    dns_timeout: float = 3.0
    dns_attempts: int = 3
    qps: float = 100.0
    limit: int | None = None
    skip_dns: bool = False
    refresh_cache: bool = False
    progress_every: int = 250_000
    write_domains: bool = True
    quiet: bool = False
    on_event: "Callable[[dict], None] | None" = None


@dataclass
class RunStats:
    total_rows: int = 0
    malformed_rows: int = 0
    syntax_valid: int = 0
    syntax_invalid: int = 0
    duplicates: int = 0
    unique_domains: int = 0
    domains_resolved_now: int = 0
    domains_from_cache: int = 0
    syntax_reasons: Counter = field(default_factory=Counter)
    domain_statuses: Counter = field(default_factory=Counter)
    buckets: Counter = field(default_factory=Counter)
    reasons: Counter = field(default_factory=Counter)
    flags: Counter = field(default_factory=Counter)
    score_histogram: Counter = field(default_factory=Counter)
    seconds_scan: float = 0.0
    seconds_dns: float = 0.0
    seconds_write: float = 0.0

    @property
    def seconds_total(self) -> float:
        return self.seconds_scan + self.seconds_dns + self.seconds_write

    @property
    def kept(self) -> int:
        return self.buckets.get(BUCKET_VERIFY, 0)

    @property
    def rejected(self) -> int:
        return self.buckets.get(BUCKET_REJECT, 0)

    @property
    def review(self) -> int:
        return self.buckets.get(BUCKET_REVIEW, 0)

    @property
    def filtered_fraction(self) -> float:
        if not self.total_rows:
            return 0.0
        return (self.rejected + self.review) / self.total_rows


def open_text(path: Path, mode: str = "rt") -> TextIO:
    """Open a plain or gzipped text file with tolerant decoding.

    Bulk lead exports are routinely mis-encoded. Replacing undecodable bytes
    beats aborting a ten-million-row run on row 4,812,003.
    """
    if str(path) == "-":
        return sys.stdin if "r" in mode else sys.stdout
    if path.suffix == ".gz":
        return gzip.open(path, mode, encoding="utf-8", errors="replace", newline="")
    return open(path, mode, encoding="utf-8", errors="replace", newline="")


def sniff_delimiter(path: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    with open_text(path) as handle:
        sample = handle.read(64 * 1024)
    if not sample:
        return ","
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        first_line = sample.splitlines()[0] if sample.splitlines() else ""
        for candidate in ("\t", ";", "|", ","):
            if candidate in first_line:
                return candidate
        return ","


def resolve_email_column(header: Sequence[str], explicit: str | None) -> int:
    """Find the index of the address column, by name or position."""
    if explicit is not None:
        if explicit.isdigit():
            index = int(explicit)
            if not 0 <= index < len(header):
                raise ValueError(
                    f"column index {index} is outside the {len(header)}-column header"
                )
            return index
        lowered = [h.strip().lower() for h in header]
        if explicit.strip().lower() in lowered:
            return lowered.index(explicit.strip().lower())
        raise ValueError(
            f"column {explicit!r} not found; header is {list(header)}"
        )

    lowered = [h.strip().lower().replace(" ", "_") for h in header]
    for hint in EMAIL_COLUMN_HINTS:
        if hint in lowered:
            return lowered.index(hint)
    for index, name in enumerate(lowered):
        if "email" in name or "e_mail" in name:
            return index
    for index, name in enumerate(lowered):
        # "mail" alone is weaker evidence, and "mailing_address" is a postal
        # address, so it only gets a look once nothing better has matched.
        if "mail" in name and "mailing" not in name:
            return index
    raise ValueError(
        "could not identify an email column; pass --email-column with a name "
        f"or a 0-based index. Header: {list(header)}"
    )


def _hash64(value: str) -> int:
    """64-bit digest used for the duplicate set.

    Storing digests instead of strings cuts the memory of a ten-million-row
    dedupe from several gigabytes to a few hundred megabytes. At that scale
    the chance of any collision at all is around three in a million, which is
    an acceptable price for keeping the run inside RAM.
    """
    return int.from_bytes(hashlib.blake2b(value.encode("utf-8"), digest_size=8).digest(), "big")


class _ScoreShardWriter:
    """Writer facade that routes each row to the shard for its score.

    Stands in for a ``csv.writer`` so the emit path does not need to know
    whether sorting is on.
    """

    def __init__(self, shard_writers: dict, score_index: int):
        self._shards = shard_writers
        self._score_index = score_index

    def writerow(self, row: list) -> None:
        try:
            score = int(row[self._score_index])
        except (ValueError, IndexError, TypeError):
            score = 0
        self._shards[max(0, min(100, score))].writerow(row)


class Pipeline:
    def __init__(self, config: RunConfig):
        self.config = config
        self.stats = RunStats()
        self._delimiter = ","
        self._email_index = 0
        self._header: list[str] = []

    # -- plumbing ---------------------------------------------------------

    def _log(self, message: str) -> None:
        if not self.config.quiet:
            print(message, file=sys.stderr, flush=True)

    def _event(self, phase: str, **fields) -> None:
        """Emit structured progress for anything driving this programmatically.

        The log lines are for humans watching a terminal; a UI needs numbers
        it can put in a progress bar without parsing prose.
        """
        if self.config.on_event is not None:
            payload = {"phase": phase}
            payload.update(fields)
            try:
                self.config.on_event(payload)
            except Exception:
                # A broken listener must never take the run down with it.
                pass

    def _iter_rows(self) -> Iterator[list[str]]:
        """Yield data rows, skipping the header when there is one."""
        with open_text(self.config.input_path) as handle:
            reader = csv.reader(handle, delimiter=self._delimiter)
            if self.config.has_header:
                next(reader, None)
            for count, row in enumerate(reader):
                if self.config.limit is not None and count >= self.config.limit:
                    return
                yield row

    def _read_header(self) -> list[str]:
        with open_text(self.config.input_path) as handle:
            reader = csv.reader(handle, delimiter=self._delimiter)
            first = next(reader, [])
        if self.config.has_header:
            return [cell.strip() for cell in first]
        return [f"column_{i}" for i in range(len(first))]

    def prepare(self) -> None:
        self._delimiter = sniff_delimiter(self.config.input_path, self.config.delimiter)
        self._header = self._read_header()
        if not self._header:
            raise ValueError(f"{self.config.input_path} appears to be empty")
        self._email_index = resolve_email_column(self._header, self.config.email_column)
        self._log(
            f"input: {self.config.input_path} "
            f"(delimiter={self._delimiter!r}, "
            f"email column={self._header[self._email_index]!r} "
            f"at index {self._email_index})"
        )

    def _extract(self, row: list[str]) -> str | None:
        if self._email_index >= len(row):
            return None
        return row[self._email_index]

    # -- pass one ---------------------------------------------------------

    def scan(self) -> set[str]:
        """Validate every row and return the set of distinct live domains."""
        started = time.monotonic()
        meter = Throughput()
        domains: set[str] = set()
        stats = self.stats

        for row in self._iter_rows():
            stats.total_rows += 1
            raw = self._extract(row)
            if raw is None:
                stats.malformed_rows += 1
                stats.syntax_invalid += 1
                stats.syntax_reasons["missing_email_column"] += 1
                continue

            result = syntax_mod.validate(raw)
            if result.ok:
                stats.syntax_valid += 1
                domains.add(result.domain)
            else:
                stats.syntax_invalid += 1
                stats.syntax_reasons[result.reason] += 1

            if (
                stats.total_rows % self.config.progress_every == 0
                and not self.config.quiet
            ):
                rate = meter.rate(stats.total_rows)
                self._log(
                    f"  scan: {stats.total_rows:,} rows "
                    f"({rate:,.0f}/s) · {len(domains):,} distinct domains"
                )
            if stats.total_rows % 25_000 == 0:
                self._event(
                    "scan", rows=stats.total_rows, domains=len(domains),
                    rate=meter.rate(stats.total_rows),
                )

        stats.unique_domains = len(domains)
        stats.seconds_scan = time.monotonic() - started
        self._event(
            "scan_done", rows=stats.total_rows, domains=len(domains),
            valid=stats.syntax_valid, seconds=stats.seconds_scan,
        )
        self._log(
            f"scan complete: {stats.total_rows:,} rows in "
            f"{stats.seconds_scan:,.1f}s · {stats.syntax_valid:,} syntactically valid "
            f"· {stats.unique_domains:,} distinct domains"
        )
        return domains

    # -- dns stage --------------------------------------------------------

    def resolve(self, domains: set[str], cache: DomainCache) -> dict[str, str]:
        """Resolve whatever the cache does not already know."""
        started = time.monotonic()

        known = {} if self.config.refresh_cache else cache.fresh_statuses()
        todo = sorted(domains - known.keys())
        self.stats.domains_from_cache = len(domains) - len(todo)
        self.stats.domains_resolved_now = len(todo)

        if self.config.skip_dns:
            self._log("DNS stage skipped (--skip-dns); unresolved domains -> unknown")
            self.stats.seconds_dns = 0.0
            return known

        self._log(
            f"DNS: {len(todo):,} domains to resolve "
            f"({self.stats.domains_from_cache:,} served from cache)"
        )

        if todo:
            meter = Throughput()
            limiter_box: list = []

            def progress(done: int, total: int, counts: Counter) -> None:
                rate = meter.rate(done)
                if self.config.quiet:
                    self._event(
                        "dns", done=done, total=total, rate=rate,
                        live=counts.get("mx_ok", 0) + counts.get("a_fallback", 0),
                    )
                    return
                eta = meter.eta_seconds(done, total)
                live = counts.get("mx_ok", 0) + counts.get("a_fallback", 0)
                self._event("dns", done=done, total=total, rate=rate, live=live)
                paced = f", {limiter_box[0].qps:,.0f} qps" if limiter_box else ""
                self._log(
                    f"  dns: {done:,}/{total:,} ({rate:,.0f}/s{paced}, "
                    f"eta {eta / 60:,.1f}m) · {live:,} mail-capable"
                )

            kwargs = {
                "concurrency": self.config.concurrency,
                "timeout": self.config.dns_timeout,
                "attempts": self.config.dns_attempts,
                "qps": self.config.qps,
                "progress": progress,
                "limiter_out": limiter_box,
            }
            if self.config.resolvers:
                kwargs["resolvers"] = tuple(self.config.resolvers)
            resolve_domains_sync(todo, cache, **kwargs)

        statuses = cache.fresh_statuses()
        self.stats.seconds_dns = time.monotonic() - started
        self._event(
            "dns_done", resolved=self.stats.domains_resolved_now,
            cached=self.stats.domains_from_cache, seconds=self.stats.seconds_dns,
        )
        self._log(f"DNS complete in {self.stats.seconds_dns / 60:,.1f}m")
        return statuses

    # -- pass two ---------------------------------------------------------

    def write(self, domain_status: dict[str, str]) -> dict[str, Path]:
        """Re-stream the input and route every row to its bucket."""
        started = time.monotonic()
        out_dir = self.config.output_dir
        out_dir.mkdir(parents=True, exist_ok=True)

        paths = {
            BUCKET_VERIFY: out_dir / "verify.csv",
            BUCKET_REJECT: out_dir / "rejected.csv",
            BUCKET_REVIEW: out_dir / "review.csv",
        }
        handles: dict[str, TextIO] = {}
        writers: dict[str, csv.writer] = {}  # type: ignore[valid-type]
        for bucket, path in paths.items():
            handle = open(path, "w", encoding="utf-8", newline="")
            handles[bucket] = handle
            writer = csv.writer(handle)
            writer.writerow(list(self._header) + list(OUTPUT_COLUMNS))
            writers[bucket] = writer

        # Sorting the kept rows by score means a capped budget can take the
        # top slice of the file rather than a random one. Scores are integers
        # 0-100, so this is a counting sort over 101 shard files: one linear
        # pass, constant memory, and it does not care that the file has ten
        # million rows in it.
        shards: dict[int, TextIO] = {}
        shard_writers: dict[int, csv.writer] = {}  # type: ignore[valid-type]
        shard_dir = out_dir / ".sort"
        if self.config.sort_by_score:
            shard_dir.mkdir(parents=True, exist_ok=True)
            for score in range(101):
                handle = open(
                    shard_dir / f"{score:03d}.csv", "w", encoding="utf-8", newline=""
                )
                shards[score] = handle
                shard_writers[score] = csv.writer(handle)
            writers[BUCKET_VERIFY] = _ScoreShardWriter(
                shard_writers, len(self._header) + 1
            )

        seen: set[int] = set()
        stats = self.stats
        policy = self.config.policy
        meter = Throughput()
        processed = 0

        try:
            for row in self._iter_rows():
                processed += 1
                raw = self._extract(row) or ""
                result = syntax_mod.validate(raw)

                if not result.ok:
                    verdict = score_address(
                        syntax_ok=False,
                        syntax_reason=result.reason,
                        classification=classify_mod.Classification(),
                        domain_status=STATUS_UNKNOWN,
                        policy=policy,
                    )
                    classification = classify_mod.Classification()
                    status = ""
                else:
                    if self.config.dedupe:
                        key = _hash64(
                            syntax_mod.dedupe_key(
                                result.local,
                                result.domain,
                                aggressive=self.config.aggressive_dedupe,
                            )
                        )
                        if key in seen:
                            stats.duplicates += 1
                            verdict = duplicate_verdict()
                            self._emit(
                                writers[verdict.bucket], row, result.email,
                                verdict, "", "duplicate", "",
                            )
                            stats.buckets[verdict.bucket] += 1
                            stats.reasons[verdict.reason] += 1
                            continue
                        seen.add(key)

                    classification = classify_mod.classify(
                        result.local,
                        result.domain,
                        detect_typos=self.config.detect_typos,
                    )
                    status = domain_status.get(result.domain, STATUS_UNKNOWN)
                    verdict = score_address(
                        syntax_ok=True,
                        syntax_reason="",
                        classification=classification,
                        domain_status=status,
                        policy=policy,
                    )
                    stats.domain_statuses[status] += 1
                    if classification.is_disposable:
                        stats.flags["disposable"] += 1
                    if classification.is_free:
                        stats.flags["free"] += 1
                    if classification.is_role:
                        stats.flags["role"] += 1
                    if classification.typo_suggestion:
                        stats.flags["typo"] += 1

                stats.buckets[verdict.bucket] += 1
                stats.reasons[verdict.reason] += 1
                stats.score_histogram[verdict.score // 10 * 10] += 1

                self._emit(
                    writers[verdict.bucket],
                    row,
                    result.email,
                    verdict,
                    classification.flags,
                    status,
                    classification.typo_suggestion,
                )

                if processed % 25_000 == 0:
                    self._event(
                        "write", rows=processed, total=stats.total_rows,
                        kept=stats.kept, rejected=stats.rejected,
                    )
                if processed % self.config.progress_every == 0 and not self.config.quiet:
                    self._log(
                        f"  write: {processed:,} rows "
                        f"({meter.rate(processed):,.0f}/s) · "
                        f"{stats.kept:,} kept for verification"
                    )
        finally:
            for handle in handles.values():
                handle.close()
            for handle in shards.values():
                handle.close()

        if self.config.sort_by_score:
            self._merge_score_shards(paths[BUCKET_VERIFY], shard_dir)

        stats.seconds_write = time.monotonic() - started
        self._log(
            f"write complete in {stats.seconds_write:,.1f}s · "
            f"{stats.kept:,} to verify · {stats.rejected:,} rejected · "
            f"{stats.review:,} to review"
        )
        return paths

    def _merge_score_shards(self, target: Path, shard_dir: Path) -> None:
        """Concatenate the score shards into one file, best first."""
        with open(target, "a", encoding="utf-8", newline="") as out:
            for score in range(100, -1, -1):
                shard = shard_dir / f"{score:03d}.csv"
                if not shard.exists():
                    continue
                with open(shard, "r", encoding="utf-8", newline="") as handle:
                    shutil.copyfileobj(handle, out)
                shard.unlink()
        try:
            shard_dir.rmdir()
        except OSError:
            pass

    def _emit(
        self,
        writer,
        row: list[str],
        email: str,
        verdict,
        flags: str,
        status: str,
        suggestion: str,
    ) -> None:
        padded = list(row)
        if len(padded) < len(self._header):
            padded += [""] * (len(self._header) - len(padded))
        writer.writerow(
            padded
            + [email, verdict.score, verdict.bucket, verdict.reason, flags, status, suggestion]
        )

    # -- driver -----------------------------------------------------------

    def run(self) -> tuple[RunStats, dict[str, Path]]:
        self.prepare()
        domains = self.scan()
        with DomainCache(self.config.cache_path) as cache:
            statuses = self.resolve(domains, cache)
            if self.config.write_domains:
                self._write_domain_report(cache, domains)
        paths = self.write(statuses)
        return self.stats, paths

    def _write_domain_report(self, cache: DomainCache, domains: set[str]) -> None:
        path = self.config.output_dir / "domains.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["domain", "status", "mx_hosts", "rcode"])
            for record in cache.iter_records():
                if record.domain in domains:
                    writer.writerow(
                        [record.domain, record.status, record.mx_hosts, record.rcode]
                    )
