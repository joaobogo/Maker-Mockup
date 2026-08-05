"""Can this machine actually verify email addresses over SMTP?

Stage two has prerequisites that have nothing to do with the code: outbound
port 25, an IP with matching forward and reverse DNS, and a sender identity
the receiving side will accept. Getting any of them wrong does not produce an
error -- it produces a run where every address comes back undetermined, hours
later, which looks exactly like a list full of unverifiable addresses.

So this checks the host before you commit a run to it, and says which thing
is wrong and what to do about it. Most checks are DNS lookups, so they work
even on a host where port 25 is firewalled and the SMTP checks cannot run.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from .dnsclient import (
    QTYPE_A,
    QTYPE_MX,
    QTYPE_PTR,
    QTYPE_TXT,
    RCODE_NOERROR,
    RCODE_NXDOMAIN,
    DNSTimeout,
    Resolver,
)
from .smtp import SMTPError, SMTPSession

PASS = "pass"
FAIL = "fail"
WARN = "warn"
SKIP = "skip"

# Resolvers that answer "what is my public address", over DNS rather than
# HTTP, so this works on a host with no outbound web access.
OPENDNS_SERVERS = ("208.67.222.222", "208.67.220.220")

# Well-known exchangers used purely as a connectivity target.
PORT25_TARGETS = (
    "gmail-smtp-in.l.google.com",
    "mx1.mail.icloud.com",
    "mx01.mail.com",
)

# Public blocklists that matter for whether probes get answered.
DNSBLS = (
    ("zen.spamhaus.org", "Spamhaus ZEN"),
    ("b.barracudacentral.org", "Barracuda"),
    ("bl.spamcop.net", "SpamCop"),
)


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""
    fix: str = ""

    @property
    def ok(self) -> bool:
        return self.status in (PASS, SKIP)


@dataclass
class Diagnosis:
    checks: list[Check] = field(default_factory=list)
    public_ip: str = ""
    # False when the address we found belongs to a resolver or proxy rather
    # than to this host. Checks that depend on it must not report blocking
    # failures, because they would be judging somebody else's IP.
    ip_trusted: bool = True

    def add(self, *checks: Check) -> None:
        self.checks.extend(checks)

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if c.status == FAIL]

    @property
    def warnings(self) -> list[Check]:
        return [c for c in self.checks if c.status == WARN]

    @property
    def can_verify(self) -> bool:
        return not self.failures


def reverse_ip(ip: str) -> str:
    return ".".join(reversed(ip.split(".")))


async def _first_record(resolver: Resolver, name: str, qtype: int) -> list[str]:
    try:
        answer = await resolver.query(name, qtype)
    except (DNSTimeout, ValueError):
        return []
    if answer.rcode != RCODE_NOERROR:
        return []
    return answer.records


def _looks_like_ipv4(value: str) -> bool:
    parts = value.split(".")
    return len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts)


async def check_public_ip(diagnosis: Diagnosis) -> None:
    """Ask the DNS system which address the world sees us as.

    Every method here reports the address that reached the *authoritative*
    server, which is the host's own address only when it queries directly.
    Behind a forwarding resolver or an egress proxy the answer is that
    infrastructure's address instead, so the result is labelled rather than
    trusted blindly -- reverse DNS for the wrong IP is worse than none.
    """
    attempts = (
        (("216.239.32.10", "216.239.34.10"), "o-o.myaddr.l.google.com", QTYPE_TXT),
        (("193.108.88.1", "23.211.61.1"), "whoami.akamai.net", QTYPE_A),
        (OPENDNS_SERVERS, "myip.opendns.com", QTYPE_A),
    )

    subnet = ""
    for servers, name, qtype in attempts:
        try:
            async with Resolver(servers, timeout=5.0, attempts=2) as resolver:
                records = await _first_record(resolver, name, qtype)
        except (OSError, DNSTimeout):
            continue

        for record in records:
            # Google also returns an "edns0-client-subnet a.b.c.0/24" line,
            # which is the closest thing to the real client network when a
            # forwarder is in the path.
            if record.startswith("edns0-client-subnet"):
                subnet = record.split(None, 1)[-1]
            elif _looks_like_ipv4(record) and not diagnosis.public_ip:
                diagnosis.public_ip = record
        if diagnosis.public_ip:
            break

    if not diagnosis.public_ip:
        diagnosis.add(
            Check(
                "Public IP",
                WARN,
                "could not determine the outbound address",
                "Reverse DNS and blocklist checks need it, so they will be "
                "skipped. The port 25 check below still tells you what matters.",
            )
        )
        return

    if subnet and not subnet.startswith(diagnosis.public_ip.rsplit(".", 1)[0]):
        # The address that reached the authoritative server is not on the
        # client's own network, so a forwarder answered for us.
        diagnosis.add(
            Check(
                "Public IP",
                WARN,
                f"{diagnosis.public_ip} (client subnet reported as {subnet})",
                "DNS is going through a forwarder or proxy, so this is that "
                "infrastructure's address, not this host's. Confirm the real "
                "outbound IP with your provider before trusting the reverse "
                "DNS and blocklist results below.",
            )
        )
        diagnosis.ip_trusted = False
        return

    diagnosis.add(Check("Public IP", PASS, diagnosis.public_ip))


async def check_reverse_dns(diagnosis: Diagnosis, helo: str) -> None:
    """Reverse DNS, forward-confirmed, and whether HELO matches it.

    This is the check people skip and then cannot explain why their probes
    get refused. Receiving servers weigh forward-confirmed reverse DNS
    heavily, and a HELO name that does not belong to the connecting IP is a
    standard spam signal.
    """
    ip = diagnosis.public_ip
    if not ip:
        diagnosis.add(Check("Reverse DNS", SKIP, "public IP unknown"))
        return

    async with Resolver(timeout=5.0, attempts=2) as resolver:
        ptr = await _first_record(resolver, f"{reverse_ip(ip)}.in-addr.arpa", QTYPE_PTR)
        if not ptr:
            diagnosis.add(
                Check(
                    "Reverse DNS",
                    FAIL if diagnosis.ip_trusted else WARN,
                    f"{ip} has no PTR record",
                    "Set reverse DNS for this IP to a hostname you control. On "
                    "most providers this is one field in the instance or IP "
                    "settings. Without it, well-run servers refuse the probe.",
                )
            )
            return

        ptr_name = ptr[0].rstrip(".")
        forward = await _first_record(resolver, ptr_name, QTYPE_A)
        if ip in forward:
            diagnosis.add(
                Check("Reverse DNS", PASS, f"{ip} → {ptr_name} → {ip}")
            )
        else:
            diagnosis.add(
                Check(
                    "Reverse DNS",
                    WARN,
                    f"{ip} → {ptr_name}, but that name resolves to "
                    f"{', '.join(forward) or 'nothing'}",
                    "Forward and reverse must agree. Point an A record for "
                    f"{ptr_name} at {ip}.",
                )
            )

        # The HELO name is what we announce; it should be this machine.
        helo_addrs = await _first_record(resolver, helo, QTYPE_A)
        if not helo_addrs:
            diagnosis.add(
                Check(
                    "HELO hostname",
                    FAIL,  # a HELO name that does not resolve is wrong either way
                    f"{helo} does not resolve",
                    f"Use a hostname with an A record pointing at {ip}.",
                )
            )
        elif ip in helo_addrs:
            diagnosis.add(Check("HELO hostname", PASS, f"{helo} → {ip}"))
        else:
            diagnosis.add(
                Check(
                    "HELO hostname",
                    WARN,
                    f"{helo} resolves to {', '.join(helo_addrs)}, not {ip}",
                    f"Announce a name that belongs to this machine. {ptr_name} "
                    "would be the obvious choice.",
                )
            )


async def check_sender_domain(diagnosis: Diagnosis, mail_from: str) -> None:
    """The envelope sender should be a domain that can receive mail."""
    domain = mail_from.rpartition("@")[2].lower()
    if not domain:
        diagnosis.add(Check("Sender domain", FAIL, f"{mail_from} has no domain part"))
        return

    async with Resolver(timeout=5.0, attempts=2) as resolver:
        mx = await _first_record(resolver, domain, QTYPE_MX)
        if mx:
            diagnosis.add(Check("Sender domain", PASS, f"{domain} has {len(mx)} MX"))
        else:
            diagnosis.add(
                Check(
                    "Sender domain",
                    WARN,
                    f"{domain} has no MX record",
                    "Some receivers reject a sender whose domain cannot itself "
                    "accept mail, including the bounces your probe may generate.",
                )
            )

        txt = await _first_record(resolver, domain, QTYPE_TXT)
        spf = [t for t in txt if t.lower().startswith("v=spf1")]
        if not spf:
            diagnosis.add(
                Check(
                    "SPF record",
                    WARN,
                    f"{domain} publishes no SPF record",
                    f"Publish one authorising {diagnosis.public_ip or 'this host'}, "
                    "e.g. \"v=spf1 ip4:<your ip> -all\".",
                )
            )
        elif diagnosis.public_ip and diagnosis.public_ip in spf[0]:
            diagnosis.add(Check("SPF record", PASS, "this IP is listed explicitly"))
        else:
            diagnosis.add(
                Check(
                    "SPF record",
                    PASS,
                    spf[0][:110],
                    "This IP is not named directly; check any include: covers it.",
                )
            )


async def check_blocklists(diagnosis: Diagnosis) -> None:
    """Is the connecting IP on a public blocklist?

    A listed IP gets refused by a large share of receivers, which the run
    would report as ``blocked`` for thousands of addresses that are perfectly
    fine. Worth knowing in the ten seconds this takes rather than afterwards.
    """
    ip = diagnosis.public_ip
    if not ip:
        diagnosis.add(Check("Blocklists", SKIP, "public IP unknown"))
        return

    reversed_ip = reverse_ip(ip)
    listed, unavailable = [], []

    async with Resolver(timeout=5.0, attempts=2) as resolver:
        for zone, label in DNSBLS:
            try:
                answer = await resolver.query(f"{reversed_ip}.{zone}", QTYPE_A)
            except (DNSTimeout, ValueError):
                unavailable.append(label)
                continue

            if answer.rcode == RCODE_NXDOMAIN:
                continue  # not listed
            if answer.rcode != RCODE_NOERROR or not answer.records:
                unavailable.append(label)
                continue
            # 127.255.255.x means the blocklist refused the query itself,
            # which public resolvers routinely trigger. Not a listing.
            if any(r.startswith("127.255.255.") for r in answer.records):
                unavailable.append(label)
                continue
            listed.append(f"{label} ({answer.records[0]})")

    if listed:
        diagnosis.add(
            Check(
                "Blocklists",
                FAIL if diagnosis.ip_trusted else WARN,
                f"{ip} is listed on {', '.join(listed)}",
                "Probes from a listed IP get refused, and the run will report "
                "'blocked' for addresses that are fine. Request delisting, or "
                "use a different address.",
            )
        )
    elif unavailable and len(unavailable) == len(DNSBLS):
        diagnosis.add(
            Check(
                "Blocklists",
                WARN,
                f"no blocklist could be queried ({', '.join(unavailable)})",
                "Public resolvers are often refused by these zones. Re-check "
                "from a host running its own resolver before trusting this.",
            )
        )
    else:
        checked = [label for _zone, label in DNSBLS if label not in unavailable]
        diagnosis.add(Check("Blocklists", PASS, f"not listed on {', '.join(checked)}"))


async def check_port25(diagnosis: Diagnosis, helo: str, mail_from: str, port: int = 25) -> None:
    """The one that decides whether any of this is possible."""
    reachable = None
    errors = []

    for host in PORT25_TARGETS:
        session = SMTPSession(
            host, port=port, helo=helo, mail_from=mail_from, timeout=12.0
        )
        try:
            reply = await session.open()
        except SMTPError as exc:
            errors.append(f"{host}: {exc}")
            await session.close()
            continue

        await session.close()
        reachable = (host, reply)
        break

    if reachable is None:
        diagnosis.add(
            Check(
                f"Outbound port {port}",
                FAIL,
                "no mail server could be reached — " + (errors[0] if errors else ""),
                "Outbound port 25 is blocked. Most cloud providers block it by "
                "default and will unblock on request; residential ISPs will "
                "not. Without it the SMTP stage cannot run at all, and stage "
                "one plus a vendor is the realistic path.",
            )
        )
        diagnosis.add(Check("SMTP handshake", SKIP, "port 25 unreachable"))
        return

    host, reply = reachable
    diagnosis.add(Check(f"Outbound port {port}", PASS, f"reached {host}"))

    if reply.ok:
        diagnosis.add(
            Check("SMTP handshake", PASS, f"{host} accepted EHLO {helo} ({reply.code})")
        )
    else:
        diagnosis.add(
            Check(
                "SMTP handshake",
                FAIL,
                f"{host} answered {reply}",
                "The connection works but the server refused this identity. "
                "Usually reverse DNS or a blocklist; see the checks above.",
            )
        )


async def diagnose(
    helo: str, mail_from: str, *, port: int = 25, skip_smtp: bool = False
) -> Diagnosis:
    """Run every check and return the collected result."""
    diagnosis = Diagnosis()
    await check_public_ip(diagnosis)
    await check_reverse_dns(diagnosis, helo)
    await check_sender_domain(diagnosis, mail_from)
    await check_blocklists(diagnosis)
    if skip_smtp:
        diagnosis.add(Check(f"Outbound port {port}", SKIP, "skipped on request"))
        diagnosis.add(Check("SMTP handshake", SKIP, "skipped on request"))
    else:
        await check_port25(diagnosis, helo, mail_from, port)
    return diagnosis


def diagnose_sync(helo: str, mail_from: str, **kwargs) -> Diagnosis:
    return asyncio.run(diagnose(helo, mail_from, **kwargs))


SYMBOLS = {PASS: "ok  ", FAIL: "FAIL", WARN: "warn", SKIP: "--  "}


def render(diagnosis: Diagnosis) -> str:
    lines = ["", "SMTP verification readiness", "=" * 52, ""]
    for check in diagnosis.checks:
        lines.append(f"  [{SYMBOLS[check.status]}] {check.name}")
        if check.detail:
            lines.append(f"           {check.detail}")
        if check.fix and check.status in (FAIL, WARN):
            for i, chunk in enumerate(_wrap(check.fix, 62)):
                lines.append(f"           {'→ ' if i == 0 else '  '}{chunk}")
        lines.append("")

    lines.append("-" * 52)
    summary = []
    if not diagnosis.ip_trusted:
        summary.append(
            "Note: the outbound address could not be established, so the "
            "reverse DNS and blocklist results above are advisory only."
        )
    if diagnosis.can_verify and not diagnosis.warnings:
        summary.append("Ready. SMTP verification should work from this host.")
    elif diagnosis.can_verify:
        summary.append(
            f"Usable, with {len(diagnosis.warnings)} warning(s). Probing will "
            "work but some receivers may refuse this identity."
        )
    else:
        summary.append(
            f"Not ready: {len(diagnosis.failures)} blocking problem(s). "
            "Fix those before starting a run, or the results will be "
            "undetermined rather than wrong."
        )
    for paragraph in summary:
        lines.extend(_wrap(paragraph, 72))
    lines.append("")
    return "\n".join(lines)


def _wrap(text: str, width: int) -> list[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        if len(current) + len(word) + 1 > width:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        lines.append(current)
    return lines
