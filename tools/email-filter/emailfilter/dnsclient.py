"""A minimal asyncio DNS client built on the standard library only.

Why not dnspython: at ten-million-address scale the bottleneck is how many
queries can be kept in flight on a single event loop, and how precisely
timeouts, retries and per-resolver fan-out can be tuned. A thread-per-query
stub resolver caps out early. This module multiplexes thousands of
concurrent queries over one UDP socket per upstream resolver, keyed on the
DNS message ID, with an automatic TCP retry when a response is truncated.

Only the record types we actually need are parsed: MX, A, AAAA, TXT
and PTR.
"""

from __future__ import annotations

import asyncio
import random
import socket
import struct
from dataclasses import dataclass, field

QTYPE_A = 1
QTYPE_AAAA = 28
QTYPE_MX = 15
QTYPE_CNAME = 5
QTYPE_TXT = 16
QTYPE_PTR = 12

RCODE_NOERROR = 0
RCODE_FORMERR = 1
RCODE_SERVFAIL = 2
RCODE_NXDOMAIN = 3
RCODE_NOTIMP = 4
RCODE_REFUSED = 5

RCODE_NAMES = {
    RCODE_NOERROR: "NOERROR",
    RCODE_FORMERR: "FORMERR",
    RCODE_SERVFAIL: "SERVFAIL",
    RCODE_NXDOMAIN: "NXDOMAIN",
    RCODE_NOTIMP: "NOTIMP",
    RCODE_REFUSED: "REFUSED",
}

# Public resolvers with high query ceilings. Spreading load across several
# operators keeps any single one from rate-limiting us mid-run.
DEFAULT_RESOLVERS = ("8.8.8.8", "1.1.1.1", "9.9.9.9", "8.8.4.4", "1.0.0.1")

MAX_UDP_PAYLOAD = 4096


class AdaptiveRateLimiter:
    """Paces outbound queries and backs off when the upstream pushes back.

    Measured against public resolvers, raising concurrency past roughly a
    hundred in-flight queries stops buying throughput and starts costing
    accuracy: the resolvers drop or refuse the excess, and every dropped
    packet turns into a timeout that the pipeline can only record as
    "domain unknown". A lead wrongly marked unknown costs vendor credits; a
    whole run of them costs the entire benefit of the prefilter.

    So the query rate is controlled rather than the worker count. The
    feedback signal is deliberately narrow: timeouts and REFUSED responses,
    which indicate the resolver is shedding load. SERVFAIL is excluded
    because it is usually a fact about a broken domain, and treating it as
    pressure would throttle the run to a crawl on any list with a lot of
    abandoned domains.
    """

    def __init__(
        self,
        initial_qps: float = 100.0,
        *,
        min_qps: float = 10.0,
        max_qps: float = 50_000.0,
        window: int = 250,
        # Measured against public resolvers, a comfortable operating point
        # still shows a few percent of first-attempt timeouts, so the
        # watermarks sit either side of that: speed up below 5%, back off
        # above 15%, hold steady in between. Too tight a band and the rate
        # oscillates instead of settling.
        high_watermark: float = 0.15,
        low_watermark: float = 0.05,
    ) -> None:
        self.qps = float(initial_qps)
        self.min_qps = float(min_qps)
        self.max_qps = float(max_qps)
        self.window = window
        self.high_watermark = high_watermark
        self.low_watermark = low_watermark
        self.adjustments = 0
        self._pressure = 0
        self._samples = 0
        self._next_slot = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        loop = asyncio.get_running_loop()
        async with self._lock:
            now = loop.time()
            slot = max(now, self._next_slot)
            self._next_slot = slot + (1.0 / self.qps)
        delay = slot - loop.time()
        if delay > 0:
            await asyncio.sleep(delay)

    def record(self, pressure: bool) -> None:
        self._samples += 1
        if pressure:
            self._pressure += 1
        if self._samples < self.window:
            return

        rate = self._pressure / self._samples
        if rate > self.high_watermark:
            self.qps = max(self.min_qps, self.qps * 0.6)
            self.adjustments += 1
        elif rate < self.low_watermark:
            self.qps = min(self.max_qps, self.qps * 1.25)
            self.adjustments += 1
        self._samples = 0
        self._pressure = 0


def _backoff(attempt: int) -> float:
    """Exponential backoff with jitter.

    The jitter matters more than usual here: without it, a burst of queries
    that all get throttled at once retries in lockstep and gets throttled
    again at exactly the same moment.
    """
    ceiling = min(0.25 * (2**attempt), 2.0)
    return random.uniform(ceiling * 0.5, ceiling)


class DNSTimeout(Exception):
    """No usable response after every configured attempt."""


class DNSFormatError(Exception):
    """The response could not be parsed as a DNS message."""


@dataclass(slots=True)
class Answer:
    """Parsed result of one successful query."""

    rcode: int
    records: list[str] = field(default_factory=list)
    truncated: bool = False
    server: str = ""

    @property
    def rcode_name(self) -> str:
        return RCODE_NAMES.get(self.rcode, f"RCODE{self.rcode}")


# --------------------------------------------------------------------------
# Wire format
# --------------------------------------------------------------------------


def encode_name(name: str) -> bytes:
    """Encode a domain name into DNS label format."""
    out = bytearray()
    for label in name.rstrip(".").split("."):
        raw = label.encode("ascii")
        if not raw or len(raw) > 63:
            raise ValueError(f"illegal DNS label: {label!r}")
        out.append(len(raw))
        out += raw
    out.append(0)
    if len(out) > 255:
        raise ValueError("encoded name exceeds 255 bytes")
    return bytes(out)


def parse_name(buf: bytes, offset: int) -> tuple[str, int]:
    """Decode a possibly compressed name. Returns (name, offset_after)."""
    labels: list[str] = []
    jumped = False
    after = offset
    hops = 0

    while True:
        if offset >= len(buf):
            raise DNSFormatError("name runs past end of message")
        length = buf[offset]

        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(buf):
                raise DNSFormatError("truncated compression pointer")
            pointer = ((length & 0x3F) << 8) | buf[offset + 1]
            if not jumped:
                after = offset + 2
                jumped = True
            offset = pointer
            hops += 1
            if hops > 64:
                raise DNSFormatError("compression pointer loop")
            continue

        if length == 0:
            if not jumped:
                after = offset + 1
            break

        offset += 1
        if offset + length > len(buf):
            raise DNSFormatError("label runs past end of message")
        labels.append(buf[offset : offset + length].decode("latin-1"))
        offset += length

    return ".".join(labels), after


def build_query(qid: int, name: str, qtype: int) -> bytes:
    """Build a standard recursive query message."""
    header = struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    return header + encode_name(name) + struct.pack("!HH", qtype, 1)


def _parse_ipv4(rdata: bytes) -> str:
    return ".".join(str(b) for b in rdata)


def _parse_ipv6(rdata: bytes) -> str:
    groups = [f"{rdata[i] << 8 | rdata[i + 1]:x}" for i in range(0, 16, 2)]
    return ":".join(groups)


def parse_question(buf: bytes) -> tuple[str, int] | None:
    """Return the (lowercased name, qtype) a response is answering.

    Used to confirm that a datagram actually belongs to the query waiting on
    its message ID. Returns None when the question cannot be read.
    """
    if len(buf) < 12:
        return None
    qdcount = struct.unpack("!H", buf[4:6])[0]
    if qdcount < 1:
        return None
    try:
        name, offset = parse_name(buf, 12)
        if offset + 4 > len(buf):
            return None
        qtype, _qclass = struct.unpack("!HH", buf[offset : offset + 4])
    except DNSFormatError:
        return None
    return name.lower().rstrip("."), qtype


def parse_response(buf: bytes, qtype: int) -> Answer:
    """Parse a response message, extracting records of the requested type.

    MX records come back as ``"<preference> <exchange>"``; A and AAAA as
    presentation-format addresses. Records are returned in the order the
    server sent them, after sorting MX by preference.
    """
    if len(buf) < 12:
        raise DNSFormatError("message shorter than a DNS header")

    _, flags, qdcount, ancount, _, _ = struct.unpack("!HHHHHH", buf[:12])
    truncated = bool(flags & 0x0200)
    rcode = flags & 0x000F

    offset = 12
    for _ in range(qdcount):
        _, offset = parse_name(buf, offset)
        offset += 4  # QTYPE + QCLASS

    mx: list[tuple[int, str]] = []
    plain: list[str] = []

    for _ in range(ancount):
        if offset >= len(buf):
            break
        _, offset = parse_name(buf, offset)
        if offset + 10 > len(buf):
            raise DNSFormatError("truncated resource record header")
        rtype, _rclass, _ttl, rdlength = struct.unpack(
            "!HHIH", buf[offset : offset + 10]
        )
        offset += 10
        rdata_start = offset
        if rdata_start + rdlength > len(buf):
            raise DNSFormatError("resource record data runs past end")

        if rtype == QTYPE_MX and qtype == QTYPE_MX:
            if rdlength >= 3:
                preference = struct.unpack("!H", buf[rdata_start : rdata_start + 2])[0]
                exchange, _ = parse_name(buf, rdata_start + 2)
                mx.append((preference, exchange))
        elif rtype == QTYPE_A and qtype == QTYPE_A and rdlength == 4:
            plain.append(_parse_ipv4(buf[rdata_start : rdata_start + 4]))
        elif rtype == QTYPE_AAAA and qtype == QTYPE_AAAA and rdlength == 16:
            plain.append(_parse_ipv6(buf[rdata_start : rdata_start + 16]))
        elif rtype == QTYPE_PTR and qtype == QTYPE_PTR:
            name, _ = parse_name(buf, rdata_start)
            plain.append(name.lower())
        elif rtype == QTYPE_TXT and qtype == QTYPE_TXT:
            # TXT rdata is a sequence of length-prefixed strings that the
            # sender may have split arbitrarily; joining them is correct.
            cursor, chunks = rdata_start, []
            while cursor < rdata_start + rdlength:
                size = buf[cursor]
                chunks.append(buf[cursor + 1 : cursor + 1 + size].decode("latin-1"))
                cursor += 1 + size
            plain.append("".join(chunks))

        offset = rdata_start + rdlength

    if qtype == QTYPE_MX:
        mx.sort(key=lambda item: item[0])
        records = [f"{pref} {host.lower()}" for pref, host in mx]
    else:
        records = plain

    return Answer(rcode=rcode, records=records, truncated=truncated)


# --------------------------------------------------------------------------
# Transport
# --------------------------------------------------------------------------


@dataclass(slots=True)
class _Pending:
    name: str
    qtype: int
    future: "asyncio.Future[bytes]"


class _UDPProtocol(asyncio.DatagramProtocol):
    """Demultiplexes replies on one socket back to their waiting futures."""

    def __init__(self, rcvbuf: int = 4 * 1024 * 1024) -> None:
        self.pending: dict[int, _Pending] = {}
        self.transport: asyncio.DatagramTransport | None = None
        self.mismatched = 0
        self._rcvbuf = rcvbuf

    def connection_made(self, transport) -> None:  # type: ignore[override]
        self.transport = transport
        # With hundreds of queries in flight on one socket, the default
        # receive buffer overflows during a burst and the kernel drops
        # replies silently. Those losses surface as bogus timeouts, which in
        # turn get recorded as "domain unknown".
        sock = transport.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, self._rcvbuf)
            except OSError:
                pass

    def datagram_received(self, data: bytes, addr) -> None:  # type: ignore[override]
        if len(data) < 12:
            return
        qid = struct.unpack("!H", data[:2])[0]
        entry = self.pending.get(qid)
        if entry is None:
            return

        # Message IDs get recycled, so a reply that arrives after its query
        # timed out can land on whichever query inherited the ID. Delivering
        # it would answer a question we never asked -- an MX lookup could be
        # satisfied by a stale A response and the domain would be recorded as
        # having no mail exchanger. Confirm the question first.
        question = parse_question(data)
        if question is None or question[0] != entry.name or question[1] != entry.qtype:
            self.mismatched += 1
            return

        self.pending.pop(qid, None)
        if not entry.future.done():
            entry.future.set_result(data)

    def error_received(self, exc: Exception) -> None:  # type: ignore[override]
        # ICMP port-unreachable and friends. Individual queries fall back to
        # their own timeout; failing them all here would be wrong because the
        # error is not attributable to a specific outstanding query.
        return

    def connection_lost(self, exc: Exception | None) -> None:  # type: ignore[override]
        for entry in self.pending.values():
            if not entry.future.done():
                entry.future.set_exception(exc or ConnectionError("DNS socket closed"))
        self.pending.clear()


class Resolver:
    """Async stub resolver with retries spread across several upstreams.

    Use as an async context manager so the sockets are cleaned up::

        async with Resolver() as resolver:
            answer = await resolver.query("example.com", QTYPE_MX)
    """

    def __init__(
        self,
        servers: tuple[str, ...] | list[str] = DEFAULT_RESOLVERS,
        *,
        timeout: float = 3.0,
        attempts: int = 3,
        port: int = 53,
        per_server_inflight: int = 0,
        rcvbuf: int = 4 * 1024 * 1024,
        limiter: "AdaptiveRateLimiter | None" = None,
    ) -> None:
        if not servers:
            raise ValueError("at least one resolver address is required")
        self.servers = list(servers)
        self.timeout = timeout
        self.attempts = max(1, attempts)
        self.port = port
        self.rcvbuf = rcvbuf
        # Public resolvers throttle a single source address. Capping the
        # queries outstanding per upstream keeps a burst from being answered
        # with REFUSED, which would otherwise look like a dead domain.
        self.per_server_inflight = per_server_inflight
        self.limiter = limiter
        self._endpoints: dict[str, _UDPProtocol] = {}
        self._slots: dict[str, asyncio.Semaphore] = {}
        self._next_server = random.randrange(len(self.servers))
        self._lock = asyncio.Lock()

    async def __aenter__(self) -> "Resolver":
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.close()

    async def close(self) -> None:
        for protocol in self._endpoints.values():
            if protocol.transport is not None:
                protocol.transport.close()
        self._endpoints.clear()

    async def _endpoint(self, server: str) -> _UDPProtocol:
        protocol = self._endpoints.get(server)
        if protocol is not None:
            return protocol
        async with self._lock:
            protocol = self._endpoints.get(server)
            if protocol is not None:
                return protocol
            loop = asyncio.get_running_loop()
            _, proto = await loop.create_datagram_endpoint(
                lambda: _UDPProtocol(self.rcvbuf), remote_addr=(server, self.port)
            )
            protocol = proto  # type: ignore[assignment]
            self._endpoints[server] = protocol
            return protocol

    def _slot(self, server: str) -> asyncio.Semaphore | None:
        if self.per_server_inflight <= 0:
            return None
        slot = self._slots.get(server)
        if slot is None:
            slot = asyncio.Semaphore(self.per_server_inflight)
            self._slots[server] = slot
        return slot

    def _pick_server(self) -> str:
        server = self.servers[self._next_server % len(self.servers)]
        self._next_server += 1
        return server

    @staticmethod
    def _allocate_id(pending: dict[int, _Pending]) -> int:
        for _ in range(64):
            qid = random.randrange(65536)
            if qid not in pending:
                return qid
        raise RuntimeError("DNS message ID space exhausted on this socket")

    async def _query_udp(self, server: str, name: str, qtype: int) -> bytes:
        protocol = await self._endpoint(server)
        if protocol.transport is None:
            raise ConnectionError("DNS socket is not connected")

        slot = self._slot(server)
        if slot is not None:
            await slot.acquire()
        try:
            loop = asyncio.get_running_loop()
            qid = self._allocate_id(protocol.pending)
            future: asyncio.Future[bytes] = loop.create_future()
            protocol.pending[qid] = _Pending(name.lower().rstrip("."), qtype, future)
            try:
                protocol.transport.sendto(build_query(qid, name, qtype))
                return await asyncio.wait_for(future, self.timeout)
            finally:
                protocol.pending.pop(qid, None)
        finally:
            if slot is not None:
                slot.release()

    async def _query_tcp(self, server: str, name: str, qtype: int) -> bytes:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(server, self.port), self.timeout
        )
        try:
            qid = random.randrange(65536)
            message = build_query(qid, name, qtype)
            writer.write(struct.pack("!H", len(message)) + message)
            await writer.drain()
            header = await asyncio.wait_for(reader.readexactly(2), self.timeout)
            length = struct.unpack("!H", header)[0]
            return await asyncio.wait_for(reader.readexactly(length), self.timeout)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def query(self, name: str, qtype: int) -> Answer:
        """Resolve ``name``/``qtype``, retrying across upstream resolvers.

        Raises :class:`DNSTimeout` when every attempt fails. A SERVFAIL or
        REFUSED is treated as a retryable failure rather than an answer,
        because treating it as "domain is dead" would silently discard real
        leads whenever a resolver has a bad minute.
        """
        last_error: Exception | None = None

        for attempt in range(self.attempts):
            server = self._pick_server()
            if self.limiter is not None:
                await self.limiter.acquire()
            try:
                raw = await self._query_udp(server, name, qtype)
                answer = parse_response(raw, qtype)
                answer.server = server

                if answer.truncated:
                    raw = await self._query_tcp(server, name, qtype)
                    answer = parse_response(raw, qtype)
                    answer.server = server

                if answer.rcode in (RCODE_SERVFAIL, RCODE_REFUSED, RCODE_NOTIMP):
                    # REFUSED means the resolver is shedding our load; a
                    # SERVFAIL is far more often the domain's own fault.
                    self._note(answer.rcode == RCODE_REFUSED)
                    last_error = DNSTimeout(f"{answer.rcode_name} from {server}")
                    await asyncio.sleep(_backoff(attempt))
                    continue

                self._note(False)
                return answer

            except (asyncio.TimeoutError, DNSFormatError, OSError, ConnectionError) as exc:
                self._note(True)
                last_error = exc
                await asyncio.sleep(_backoff(attempt))
            except asyncio.IncompleteReadError as exc:
                self._note(True)
                last_error = exc

        raise DNSTimeout(f"no usable answer for {name} ({last_error})")

    def _note(self, pressure: bool) -> None:
        if self.limiter is not None:
            self.limiter.record(pressure)
