"""Orchestration for the SMTP verification stage.

Work is organised by domain rather than by address. Every recipient at a
domain is checked over as few sessions as possible, in order, with a pause
between recipients. That is partly efficiency and mostly manners: a receiving
server reads one paced session very differently from a thousand parallel
connections, and the second reading gets the connecting IP blocked, at which
point the run stops learning anything about anybody.
"""

from __future__ import annotations

import asyncio
import csv
import time
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Callable, Sequence

from .domaincache import DomainCache
from .smtp import (
    SMTP_ACCEPT_ALL,
    SMTP_BLOCKED,
    SMTP_DELIVERABLE,
    SMTP_SKIPPED,
    SMTP_TEMPORARY,
    SMTP_UNDELIVERABLE,
    SMTP_UNKNOWN,
    SMTPError,
    SMTPSession,
    classify,
    random_local_part,
)
from .verifycache import ProbeRecord, VerifyCache

DATA_DIR = Path(__file__).parent / "data"


@lru_cache(maxsize=1)
def default_skip_patterns() -> tuple[str, ...]:
    path = DATA_DIR / "smtp_skip_mx.txt"
    if not path.exists():
        return ()
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip().lower()
        if line and not line.startswith("#"):
            out.append(line)
    return tuple(out)


@dataclass
class VerifyConfig:
    """Everything the SMTP stage needs, and nothing it can guess.

    ``helo`` and ``mail_from`` have no defaults on purpose. A probe from a
    host whose HELO name does not resolve back to the connecting IP, or with
    a sender at a domain you do not control, gets rejected by exactly the
    well-run servers whose answers are worth having.
    """

    helo: str
    mail_from: str
    port: int = 25
    timeout: float = 20.0
    probe_delay: float = 0.4
    max_probes_per_session: int = 50
    domain_concurrency: int = 20
    max_attempts: int = 2
    detect_catch_all: bool = True
    skip_patterns: Sequence[str] = ()
    max_per_domain: int = 0
    source_address: tuple[str, int] | None = None

    def __post_init__(self) -> None:
        if not self.helo:
            raise ValueError("--helo is required: use a hostname that resolves to this machine")
        if not self.mail_from:
            raise ValueError("--mail-from is required: use an address at a domain you control")
        if not self.skip_patterns:
            self.skip_patterns = default_skip_patterns()


@dataclass
class VerifyStats:
    domains_done: int = 0
    addresses_done: int = 0
    sessions_opened: int = 0
    catch_all_domains: int = 0
    statuses: Counter = field(default_factory=Counter)
    seconds: float = 0.0


def _mx_hosts_for(domain: str, domain_cache: DomainCache) -> list[str]:
    """Hostnames to try, best preference first."""
    record = domain_cache.get(domain)
    if record is None or not record.mx_hosts:
        return []
    hosts = []
    for host in record.mx_hosts.split(","):
        host = host.strip().rstrip(".")
        if host:
            hosts.append(host)
    return hosts


def _is_skipped(hosts: Sequence[str], patterns: Sequence[str]) -> str:
    for host in hosts:
        lowered = host.lower()
        for pattern in patterns:
            if pattern in lowered:
                return pattern
    return ""


class DomainVerifier:
    """Runs every pending recipient at one domain."""

    def __init__(self, config: VerifyConfig, cache: VerifyCache):
        self.config = config
        self.cache = cache
        self.sessions_opened = 0

    async def _open_session(self, hosts: Sequence[str]) -> tuple[SMTPSession | None, str]:
        """Open a session to the first mail exchanger that answers."""
        last_error = ""
        for host in hosts:
            session = SMTPSession(
                host,
                port=self.config.port,
                helo=self.config.helo,
                mail_from=self.config.mail_from,
                timeout=self.config.timeout,
                source_address=self.config.source_address,
            )
            try:
                reply = await session.open()
            except (SMTPError, asyncio.TimeoutError, OSError) as exc:
                last_error = f"{host}: {exc}"
                await session.close()
                continue

            self.sessions_opened += 1
            if reply.ok:
                return session, ""

            await session.close()
            # A refusal at the handshake is about us, so trying the next
            # exchanger of the same operator rarely helps, but it costs one
            # connection to find out and sometimes the backup is laxer.
            last_error = f"{host}: {reply}"
        return None, last_error

    async def _detect_catch_all(self, session: SMTPSession, domain: str) -> bool | None:
        """Probe a random recipient. True when the domain accepts anything."""
        address = f"{random_local_part()}@{domain}"
        try:
            stage, reply = await session.probe(address)
        except (SMTPError, asyncio.TimeoutError, OSError):
            return None
        outcome = classify(stage, reply)
        if outcome == SMTP_DELIVERABLE:
            return True
        if outcome == SMTP_UNDELIVERABLE:
            return False
        # Blocked or throttled on the control probe: we learned nothing, and
        # trusting the real probes after it would be unsafe.
        return None

    async def run(self, domain: str, emails: Sequence[str], hosts: Sequence[str]) -> list[ProbeRecord]:
        config = self.config

        if not hosts:
            return [
                ProbeRecord(e, domain, SMTP_UNKNOWN, 0, "no mail exchanger known")
                for e in emails
            ]

        skipped_by = _is_skipped(hosts, config.skip_patterns)
        if skipped_by:
            self.cache.set_policy(
                domain, catch_all=False, mx=hosts[0], note=f"skipped:{skipped_by}"
            )
            return [
                ProbeRecord(e, domain, SMTP_SKIPPED, 0, f"probing uninformative ({skipped_by})")
                for e in emails
            ]

        cached_policy = self.cache.get_policy(domain)
        if cached_policy is not None and cached_policy[0]:
            return [
                ProbeRecord(e, domain, SMTP_ACCEPT_ALL, 0, "domain accepts all recipients")
                for e in emails
            ]

        session, error = await self._open_session(hosts)
        if session is None:
            return [
                ProbeRecord(e, domain, SMTP_TEMPORARY, 0, f"no session: {error}")
                for e in emails
            ]

        results: list[ProbeRecord] = []
        try:
            if config.detect_catch_all and cached_policy is None:
                verdict = await self._detect_catch_all(session, domain)
                if verdict is True:
                    self.cache.set_policy(
                        domain, catch_all=True, mx=hosts[0], note="accepts random recipient"
                    )
                    return [
                        ProbeRecord(
                            e, domain, SMTP_ACCEPT_ALL, 250,
                            "domain accepts all recipients",
                        )
                        for e in emails
                    ]
                if verdict is False:
                    self.cache.set_policy(
                        domain, catch_all=False, mx=hosts[0], note="rejects random recipient"
                    )
                else:
                    # Control probe inconclusive. Anything we learn now could
                    # be a catch-all masquerading as a real mailbox.
                    return [
                        ProbeRecord(
                            e, domain, SMTP_TEMPORARY, 0,
                            "catch-all control probe inconclusive",
                        )
                        for e in emails
                    ]

            for index, email in enumerate(emails):
                if index:
                    await asyncio.sleep(config.probe_delay)

                if session.probes >= config.max_probes_per_session:
                    await session.close()
                    session, error = await self._open_session(hosts)
                    if session is None:
                        results.extend(
                            ProbeRecord(e, domain, SMTP_TEMPORARY, 0, f"reconnect failed: {error}")
                            for e in emails[index:]
                        )
                        return results

                try:
                    stage, reply = await session.probe(email)
                except (SMTPError, asyncio.TimeoutError, OSError) as exc:
                    # The connection died mid-run. Everything still pending
                    # is undetermined, not undeliverable.
                    results.append(
                        ProbeRecord(email, domain, SMTP_TEMPORARY, 0, f"session lost: {exc}")
                    )
                    results.extend(
                        ProbeRecord(e, domain, SMTP_TEMPORARY, 0, "session lost")
                        for e in emails[index + 1 :]
                    )
                    return results

                outcome = classify(stage, reply)
                results.append(
                    ProbeRecord(email, domain, outcome, reply.code, reply.text)
                )

                if outcome == SMTP_BLOCKED and stage != "rcpt":
                    # The server has stopped talking to us about anyone.
                    results.extend(
                        ProbeRecord(e, domain, SMTP_BLOCKED, reply.code, reply.text)
                        for e in emails[index + 1 :]
                    )
                    return results
        finally:
            if session is not None:
                await session.close()

        return results


async def run_verification(
    cache: VerifyCache,
    domain_cache: DomainCache,
    config: VerifyConfig,
    *,
    progress: Callable[[VerifyStats], None] | None = None,
    progress_every: int = 500,
) -> VerifyStats:
    """Work the queue until every address has a verdict or is out of attempts."""
    started = time.monotonic()
    stats = VerifyStats()
    domains = cache.pending_domains(config.max_attempts)
    if not domains:
        return stats

    semaphore = asyncio.Semaphore(config.domain_concurrency)
    lock = asyncio.Lock()

    async def handle(domain: str) -> None:
        emails = cache.pending_for_domain(
            domain, config.max_attempts, config.max_per_domain
        )
        if not emails:
            return
        hosts = _mx_hosts_for(domain, domain_cache)

        async with semaphore:
            verifier = DomainVerifier(config, cache)
            try:
                records = await verifier.run(domain, emails, hosts)
            except Exception as exc:  # one bad domain must not end the run
                records = [
                    ProbeRecord(e, domain, SMTP_UNKNOWN, 0, f"error:{type(exc).__name__}")
                    for e in emails
                ]

        async with lock:
            cache.record_many(records)
            stats.domains_done += 1
            stats.addresses_done += len(records)
            stats.sessions_opened += verifier.sessions_opened
            for record in records:
                stats.statuses[record.status] += 1
            if records and records[0].status == SMTP_ACCEPT_ALL:
                stats.catch_all_domains += 1
            if progress and stats.addresses_done % progress_every < len(records):
                progress(stats)

    await asyncio.gather(*(handle(domain) for domain, _ in domains))

    stats.seconds = time.monotonic() - started
    if progress:
        progress(stats)
    return stats


def run_verification_sync(
    cache: VerifyCache, domain_cache: DomainCache, config: VerifyConfig, **kwargs
) -> VerifyStats:
    return asyncio.run(run_verification(cache, domain_cache, config, **kwargs))


async def preflight(domain_cache: DomainCache, config: VerifyConfig, domains: Sequence[str]) -> str:
    """Confirm outbound port 25 works before committing to a long run.

    Most cloud providers block outbound 25 by default and residential ISPs
    almost always do. Discovering that three hours in, having recorded every
    address as undetermined, is a bad way to find out.
    """
    for domain in domains[:5]:
        hosts = _mx_hosts_for(domain, domain_cache)
        if not hosts:
            continue
        session = SMTPSession(
            hosts[0],
            port=config.port,
            helo=config.helo,
            mail_from=config.mail_from,
            timeout=min(config.timeout, 15.0),
            source_address=config.source_address,
        )
        try:
            reply = await session.open()
        except SMTPError as exc:
            await session.close()
            return (
                f"could not reach {hosts[0]}:{config.port} ({exc}). "
                "Outbound port 25 is almost certainly blocked. SMTP verification "
                "needs a host with port 25 open and matching forward/reverse DNS; "
                "most cloud providers block it by default and will unblock on "
                "request. Re-run with --skip-preflight to try anyway."
            )
        await session.close()
        if reply.ok:
            return ""
        return (
            f"{hosts[0]} answered the handshake with {reply}. The connecting IP "
            "is likely blocked or lacks reverse DNS; results would be "
            "undetermined rather than useful."
        )
    return ""


SMTP_OUTPUT_COLUMNS = ("ef_smtp_status", "ef_smtp_code", "ef_smtp_detail")

# Which output file each outcome lands in. Everything absent from this map is
# undetermined, which is the honest home for catch-all, blocked and greylisted.
BUCKET_FOR_STATUS = {
    SMTP_DELIVERABLE: "deliverable",
    SMTP_UNDELIVERABLE: "undeliverable",
}


def iter_csv_addresses(path, delimiter: str, index: int, has_header: bool):
    """Yield ``(row, normalised_email, domain)`` for each data row."""
    from . import syntax as syntax_mod
    from .pipeline import open_text

    with open_text(path) as handle:
        reader = csv.reader(handle, delimiter=delimiter)
        if has_header:
            next(reader, None)
        for row in reader:
            raw = row[index] if index < len(row) else ""
            result = syntax_mod.validate(raw)
            yield row, (result.email if result.ok else ""), (
                result.domain if result.ok else ""
            )


def resolve_missing_mx(
    verify_cache: VerifyCache,
    domain_cache: DomainCache,
    config: VerifyConfig,
    *,
    dns_kwargs: dict | None = None,
) -> int:
    """Resolve mail exchangers for any queued domain we do not know yet."""
    from .resolve import resolve_domains_sync

    pending = verify_cache.pending_domains(config.max_attempts)
    known = domain_cache.fresh_statuses()
    missing = [domain for domain, _ in pending if domain not in known]
    if missing:
        resolve_domains_sync(missing, domain_cache, **(dns_kwargs or {}))
    return len(missing)


def run_rounds(
    verify_cache: VerifyCache,
    domain_cache: DomainCache,
    config: VerifyConfig,
    *,
    rounds: int = 2,
    retry_after: int = 900,
    progress: Callable[[VerifyStats], None] | None = None,
    on_phase: Callable[[str, dict], None] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> VerifyStats:
    """Work the queue over several rounds, pausing for greylisting to clear.

    ``sleeper`` is injectable so tests can exercise the round logic without
    waiting a quarter of an hour for it.
    """
    total = VerifyStats()

    for round_number in range(1, max(rounds, 1) + 1):
        if round_number > 1:
            if not verify_cache.pending_domains(config.max_attempts):
                break
            # Retrying immediately just collects the same 4xx again;
            # greylisting clears on a timescale of minutes.
            if on_phase:
                on_phase("waiting", {"round": round_number, "seconds": retry_after})
            sleeper(retry_after)

        if on_phase:
            on_phase("probing", {"round": round_number})

        stats = run_verification_sync(
            verify_cache, domain_cache, config, progress=progress
        )
        if stats.addresses_done == 0:
            break
        total.domains_done += stats.domains_done
        total.sessions_opened += stats.sessions_opened
        total.catch_all_domains += stats.catch_all_domains
        total.seconds += stats.seconds

    # Final counts come from the store rather than the per-round tallies, so
    # an address retried across rounds is counted once.
    total.statuses = verify_cache.status_counts()
    total.addresses_done = sum(total.statuses.values())
    return total


def write_outputs(
    input_path,
    output_dir,
    delimiter: str,
    index: int,
    has_header: bool,
    header: list,
    cache: VerifyCache,
) -> dict:
    """Split the input into deliverable / undeliverable / undetermined."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    statuses = cache.statuses()

    paths = {
        "deliverable": output_dir / "deliverable.csv",
        "undeliverable": output_dir / "undeliverable.csv",
        "undetermined": output_dir / "undetermined.csv",
    }
    handles: dict = {}
    writers: dict = {}
    for name, path in paths.items():
        handle = open(path, "w", encoding="utf-8", newline="")
        handles[name] = handle
        writer = csv.writer(handle)
        writer.writerow(list(header) + list(SMTP_OUTPUT_COLUMNS))
        writers[name] = writer

    try:
        for row, email, _domain in iter_csv_addresses(
            input_path, delimiter, index, has_header
        ):
            status = statuses.get(email, "unknown") if email else "unknown"
            record = cache.get(email) if email else None
            bucket = BUCKET_FOR_STATUS.get(status, "undetermined")
            padded = list(row)
            if len(padded) < len(header):
                padded += [""] * (len(header) - len(padded))
            writers[bucket].writerow(
                padded
                + [status, record.code if record else 0, record.text if record else ""]
            )
    finally:
        for handle in handles.values():
            handle.close()
    return paths
