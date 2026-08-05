"""Turn a set of domains into mail-exchanger verdicts, concurrently.

The distinction that matters most here is between "this domain cannot
receive mail" and "we could not find out". Collapsing the second into the
first is the single most expensive mistake a prefilter can make, because it
throws away real leads permanently and silently. Temporary DNS failures are
retried, and anything still unresolved at the end is recorded as ``unknown``
and passed through to the paid verification stage rather than dropped.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from typing import Callable, Iterable, Sequence

from .dnsclient import (
    DEFAULT_RESOLVERS,
    AdaptiveRateLimiter,
    QTYPE_A,
    QTYPE_AAAA,
    QTYPE_MX,
    RCODE_NOERROR,
    RCODE_NXDOMAIN,
    Answer,
    DNSTimeout,
    Resolver,
)
from .domaincache import DomainCache, DomainRecord

# Domain statuses, ordered roughly from best to worst.
STATUS_MX_OK = "mx_ok"           # has mail exchangers
STATUS_A_FALLBACK = "a_fallback"  # no MX, but an address record (RFC 5321 §5.1)
STATUS_UNKNOWN = "unknown"        # DNS did not give us a usable answer
STATUS_NO_MAIL = "no_mail"        # resolves, but nothing to deliver to
STATUS_NULL_MX = "null_mx"        # explicitly refuses mail (RFC 7505)
STATUS_NXDOMAIN = "nxdomain"      # domain does not exist

# Number of resolved domains buffered before a cache commit. Small enough
# that a crash costs seconds of work, large enough to keep SQLite out of the
# hot path.
CACHE_FLUSH_SIZE = 2000

# Queue marker telling a worker to exit. A domain can never look like this.
_SENTINEL = "\x00stop"


def _mx_hosts(answer: Answer) -> list[str]:
    hosts = []
    for record in answer.records:
        _, _, host = record.partition(" ")
        hosts.append(host)
    return hosts


def _is_null_mx(hosts: Sequence[str]) -> bool:
    """RFC 7505: a single MX with an empty (root) exchange refuses mail."""
    return len(hosts) == 1 and hosts[0] in ("", ".")


async def resolve_domain(resolver: Resolver, domain: str) -> DomainRecord:
    """Resolve one domain to a mail verdict.

    Queries MX first. On NOERROR with no MX set, falls back to A and then
    AAAA, because a bare address record is an implicit mail exchanger.
    """
    try:
        answer = await resolver.query(domain, QTYPE_MX)
    except DNSTimeout as exc:
        return DomainRecord(domain, STATUS_UNKNOWN, rcode=str(exc)[:120])
    except ValueError:
        # Name that survived syntax checks but cannot be put on the wire.
        return DomainRecord(domain, STATUS_NXDOMAIN, rcode="unencodable")

    if answer.rcode == RCODE_NXDOMAIN:
        return DomainRecord(domain, STATUS_NXDOMAIN, rcode=answer.rcode_name)

    if answer.rcode == RCODE_NOERROR and answer.records:
        hosts = _mx_hosts(answer)
        if _is_null_mx(hosts):
            return DomainRecord(domain, STATUS_NULL_MX, rcode=answer.rcode_name)
        return DomainRecord(
            domain,
            STATUS_MX_OK,
            mx_hosts=",".join(hosts[:3]),
            rcode=answer.rcode_name,
        )

    if answer.rcode != RCODE_NOERROR:
        return DomainRecord(domain, STATUS_UNKNOWN, rcode=answer.rcode_name)

    # NOERROR with an empty MX set: look for an implicit exchanger.
    address_lookup_failed = ""
    for qtype in (QTYPE_A, QTYPE_AAAA):
        try:
            fallback = await resolver.query(domain, qtype)
        except (DNSTimeout, ValueError) as exc:
            # Record it, but keep trying. AAAA failing is not evidence that
            # there is no A record.
            address_lookup_failed = str(exc)[:120]
            continue
        if fallback.rcode == RCODE_NOERROR and fallback.records:
            return DomainRecord(
                domain,
                STATUS_A_FALLBACK,
                mx_hosts=",".join(fallback.records[:3]),
                rcode=fallback.rcode_name,
            )
        if fallback.rcode == RCODE_NXDOMAIN:
            return DomainRecord(domain, STATUS_NXDOMAIN, rcode=fallback.rcode_name)

    # Only concede "unknown" when no query ever came back definitively;
    # otherwise we know the domain resolves and simply takes no mail.
    if address_lookup_failed:
        return DomainRecord(
            domain, STATUS_UNKNOWN, rcode=f"mx_empty/{address_lookup_failed}"
        )
    return DomainRecord(domain, STATUS_NO_MAIL, rcode="no_mx_no_address")


async def resolve_domains(
    domains: Iterable[str],
    cache: DomainCache,
    *,
    concurrency: int = 50,
    resolvers: Sequence[str] = DEFAULT_RESOLVERS,
    timeout: float = 3.0,
    attempts: int = 3,
    qps: float = 100.0,
    min_qps: float = 10.0,
    max_qps: float = 50_000.0,
    progress: Callable[[int, int, Counter], None] | None = None,
    progress_every: int = 5000,
    limiter_out: list | None = None,
) -> Counter:
    """Resolve every domain in ``domains``, writing results into ``cache``.

    Returns a Counter of statuses. Results are committed incrementally, so
    interrupting the run and re-invoking it picks up where it stopped.
    """
    pending = list(domains)
    total = len(pending)
    counts: Counter = Counter()
    if not total:
        return counts

    per_server = max(1, concurrency // max(1, len(resolvers)))
    buffer: list[DomainRecord] = []
    done = 0

    # A bounded queue with a fixed pool of workers rather than a chunked
    # gather. Chunking imposes a barrier at every chunk boundary, so the
    # whole pool idles waiting on one domain that is burning through its
    # retries; with a queue a slow domain only occupies its own worker.
    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=concurrency * 4)

    limiter = AdaptiveRateLimiter(qps, min_qps=min_qps, max_qps=max_qps)
    if limiter_out is not None:
        limiter_out.append(limiter)

    async with Resolver(
        tuple(resolvers),
        timeout=timeout,
        attempts=attempts,
        per_server_inflight=per_server,
        limiter=limiter,
    ) as resolver:

        async def worker() -> None:
            nonlocal done, buffer
            while True:
                domain = await queue.get()
                try:
                    if domain == _SENTINEL:
                        return
                    try:
                        record = await resolve_domain(resolver, domain)
                    except Exception as exc:  # never let one domain kill the run
                        record = DomainRecord(
                            domain, STATUS_UNKNOWN, rcode=f"error:{type(exc).__name__}"
                        )

                    counts[record.status] += 1
                    buffer.append(record)
                    done += 1
                    if len(buffer) >= CACHE_FLUSH_SIZE:
                        # Snapshot and clear before the blocking write so a
                        # concurrent append cannot be dropped.
                        batch, buffer = buffer, []
                        cache.put_many(batch)
                    if progress and done % progress_every == 0:
                        progress(done, total, counts)
                finally:
                    queue.task_done()

        workers = [asyncio.create_task(worker()) for _ in range(concurrency)]
        try:
            for domain in pending:
                await queue.put(domain)
            for _ in workers:
                await queue.put(_SENTINEL)
            await asyncio.gather(*workers)
        finally:
            for task in workers:
                if not task.done():
                    task.cancel()

    if buffer:
        cache.put_many(buffer)
    if progress:
        progress(done, total, counts)
    return counts


def resolve_domains_sync(domains: Iterable[str], cache: DomainCache, **kwargs) -> Counter:
    """Blocking wrapper around :func:`resolve_domains`."""
    return asyncio.run(resolve_domains(domains, cache, **kwargs))


class Throughput:
    """Small helper for human-readable progress lines."""

    def __init__(self) -> None:
        self.started = time.monotonic()

    def rate(self, done: int) -> float:
        elapsed = max(time.monotonic() - self.started, 1e-6)
        return done / elapsed

    def eta_seconds(self, done: int, total: int) -> float:
        rate = self.rate(done)
        return (total - done) / rate if rate > 0 else float("inf")
