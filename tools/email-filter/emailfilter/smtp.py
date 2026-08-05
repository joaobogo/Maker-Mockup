"""SMTP recipient probing.

This asks a receiving mail server whether it would accept a given recipient,
by opening a normal SMTP session and stopping at ``RCPT TO``. It is the same
question a verification vendor answers, and it is the only way to learn
whether a specific mailbox exists -- DNS can only tell you about the domain.

**This module never delivers mail.** There is no ``DATA`` command anywhere in
it, and there is no code path that can send a message body. A session issues
``EHLO``, ``MAIL FROM``, ``RCPT TO``, ``RSET`` and ``QUIT``, and that is the
complete vocabulary.

Two things make probing informative rather than misleading:

* A large share of domains are catch-all: they accept every recipient at
  ``RCPT`` time and bounce later, so a 250 means nothing. Those domains are
  detected up front and their addresses are reported as undetermined rather
  than as valid.
* A server refusing *us* -- throttling, greylisting, blocking the connecting
  IP -- says nothing about the recipient. Those outcomes are kept separate
  from a genuine "no such mailbox" and are never reported as undeliverable.

Operational reality: this needs outbound port 25, a static IP with matching
forward and reverse DNS, and a real sender domain. Most cloud providers block
port 25 by default and residential ISPs almost always do.
"""

from __future__ import annotations

import asyncio
import random
import re
import string
from dataclasses import dataclass

DEFAULT_PORT = 25
LINE_LIMIT = 8192

# Where in the conversation a reply arrived. The same code means different
# things at different stages: a 550 to RCPT is about the recipient, a 550 to
# MAIL FROM or on connect is about us.
STAGE_CONNECT = "connect"
STAGE_EHLO = "ehlo"
STAGE_MAIL_FROM = "mail_from"
STAGE_RCPT = "rcpt"

# Per-address outcomes.
SMTP_DELIVERABLE = "deliverable"      # server accepted the recipient
SMTP_UNDELIVERABLE = "undeliverable"  # server said no such mailbox
SMTP_ACCEPT_ALL = "accept_all"        # domain accepts everything; uninformative
SMTP_BLOCKED = "blocked"              # server refused us, not the recipient
SMTP_TEMPORARY = "temporary"          # greylisted or throttled; retry later
SMTP_UNKNOWN = "unknown"              # no usable answer
SMTP_SKIPPED = "skipped"              # policy says probing tells us nothing here

# Enhanced status codes (RFC 3463) that unambiguously mean "no such mailbox".
# Matched before the bare reply code, because a 550 alone is ambiguous: it is
# also what a server returns when it dislikes the sender or the connecting IP.
_NO_SUCH_MAILBOX = re.compile(r"5\.(1\.[1-6]|7\.17)")

# Phrases used by servers that return a bare 550 with no enhanced code.
_NO_SUCH_MAILBOX_TEXT = re.compile(
    r"(user|mailbox|recipient|address|account)[^.]{0,30}"
    r"(unknown|not\s*found|does\s*not\s*exist|no\s*longer|unavailable|invalid|disabled)"
    r"|no\s*such\s*(user|mailbox|recipient)"
    r"|unknown\s*(user|recipient|local\s*part)"
    r"|invalid\s*(recipient|mailbox|address)"
    r"|recipient\s*rejected",
    re.IGNORECASE,
)

# Phrases meaning the server is rejecting the connection or the sender. These
# are about us, never about the recipient.
_ABOUT_US = re.compile(
    r"blocked|blacklist|blocklist|denied|reputation|spam|abuse|policy"
    r"|not\s*permitted|rejected\s*due\s*to|rate\s*limit|too\s*many"
    r"|unauthenticated|relay\s*access|client\s*host",
    re.IGNORECASE,
)


class SMTPError(Exception):
    """The session could not be carried far enough to learn anything."""


@dataclass(slots=True)
class Reply:
    code: int
    text: str

    @property
    def ok(self) -> bool:
        return 200 <= self.code < 400

    @property
    def temporary(self) -> bool:
        return 400 <= self.code < 500

    @property
    def permanent(self) -> bool:
        return self.code >= 500

    def __str__(self) -> str:
        return f"{self.code} {self.text[:120]}"


def random_local_part(length: int = 16) -> str:
    """A local part that will not exist, used to detect catch-all domains."""
    alphabet = string.ascii_lowercase + string.digits
    return "zz" + "".join(random.choice(alphabet) for _ in range(length))


def classify(stage: str, reply: Reply) -> str:
    """Map a reply at a given stage of the conversation to an outcome.

    The guiding rule is that ambiguity resolves *away* from
    ``undeliverable``. Wrongly calling a live mailbox dead deletes a real
    customer and is invisible afterwards; wrongly calling a dead one
    undetermined costs one vendor credit.
    """
    if stage in (STAGE_CONNECT, STAGE_EHLO, STAGE_MAIL_FROM):
        # Nothing at these stages is evidence about the recipient -- we have
        # not named one yet.
        if reply.temporary:
            return SMTP_TEMPORARY
        if reply.permanent:
            return SMTP_BLOCKED
        return SMTP_UNKNOWN

    if reply.ok:
        return SMTP_DELIVERABLE

    if reply.temporary:
        return SMTP_TEMPORARY

    if reply.permanent:
        text = reply.text
        if _NO_SUCH_MAILBOX.search(text):
            return SMTP_UNDELIVERABLE
        if _ABOUT_US.search(text):
            # "550 blocked by policy" is the server objecting to us while a
            # recipient happens to be on the wire. Not the recipient's fault.
            return SMTP_BLOCKED
        if _NO_SUCH_MAILBOX_TEXT.search(text):
            return SMTP_UNDELIVERABLE
        # A bare 5xx with nothing to go on. Refuse to guess.
        return SMTP_BLOCKED

    return SMTP_UNKNOWN


class SMTPSession:
    """One SMTP conversation with one mail exchanger.

    A session is reused across many recipients at the same domain: opening a
    TCP connection and an EHLO handshake per address is wasteful for us and
    looks far more like an attack to the receiving server than a single
    well-behaved session does.
    """

    def __init__(
        self,
        host: str,
        *,
        port: int = DEFAULT_PORT,
        helo: str,
        mail_from: str,
        timeout: float = 20.0,
        source_address: tuple[str, int] | None = None,
    ) -> None:
        if not helo:
            raise ValueError("a HELO name is required")
        if not mail_from:
            raise ValueError("a MAIL FROM address is required")
        self.host = host
        self.port = port
        self.helo = helo
        self.mail_from = mail_from
        self.timeout = timeout
        self.source_address = source_address
        self.banner: Reply | None = None
        self.probes = 0
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None

    # -- plumbing ---------------------------------------------------------

    async def _read_reply(self) -> Reply:
        """Read one reply, joining RFC 5321 multiline continuations."""
        assert self._reader is not None
        code = 0
        parts: list[str] = []
        while True:
            raw = await asyncio.wait_for(
                self._reader.readline(), self.timeout
            )
            if not raw:
                raise SMTPError("connection closed by server")
            if len(raw) > LINE_LIMIT:
                raise SMTPError("reply line exceeded limit")
            line = raw.decode("latin-1").rstrip("\r\n")
            if len(line) < 3 or not line[:3].isdigit():
                raise SMTPError(f"malformed reply: {line[:80]!r}")
            code = int(line[:3])
            parts.append(line[4:] if len(line) > 4 else "")
            # A hyphen in the fourth column means another line follows.
            if len(line) < 4 or line[3] != "-":
                break
        return Reply(code, " ".join(p for p in parts if p))

    async def _command(self, line: str) -> Reply:
        assert self._writer is not None
        self._writer.write(line.encode("latin-1") + b"\r\n")
        await asyncio.wait_for(self._writer.drain(), self.timeout)
        return await self._read_reply()

    # -- conversation -----------------------------------------------------

    async def open(self) -> Reply:
        """Connect and complete the EHLO handshake."""
        kwargs = {}
        if self.source_address:
            kwargs["local_addr"] = self.source_address
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port, **kwargs),
                self.timeout,
            )
        except (OSError, asyncio.TimeoutError) as exc:
            # TimeoutError stringifies to nothing, which makes for a useless
            # diagnostic; name the exception type so the message says
            # something either way.
            detail = str(exc) or type(exc).__name__
            raise SMTPError(f"connect failed: {detail}") from exc

        self.banner = await self._read_reply()
        if not self.banner.ok:
            return self.banner

        reply = await self._command(f"EHLO {self.helo}")
        if not reply.ok:
            # Ancient or minimal servers may only speak HELO.
            reply = await self._command(f"HELO {self.helo}")
        return reply

    async def probe(self, address: str) -> tuple[str, Reply]:
        """Ask whether ``address`` would be accepted.

        Returns the stage the conversation stopped at and the reply. The
        session is reset afterwards so the next recipient starts clean.
        """
        if self._writer is None:
            raise SMTPError("session is not open")

        reply = await self._command(f"MAIL FROM:<{self.mail_from}>")
        if not reply.ok:
            return STAGE_MAIL_FROM, reply

        reply = await self._command(f"RCPT TO:<{address}>")
        self.probes += 1

        # RSET clears the transaction so the connection can be reused. It is
        # also the point at which a message would have been sent, had this
        # been a mail client. It is not one.
        try:
            await self._command("RSET")
        except (SMTPError, asyncio.TimeoutError, OSError):
            # A server that drops us after one recipient is common. The
            # reply we already have is still valid.
            pass

        return STAGE_RCPT, reply

    async def close(self) -> None:
        if self._writer is None:
            return
        try:
            await asyncio.wait_for(self._command("QUIT"), min(self.timeout, 5.0))
        except (SMTPError, asyncio.TimeoutError, OSError, ConnectionError):
            pass
        try:
            self._writer.close()
            await asyncio.wait_for(self._writer.wait_closed(), 5.0)
        except (asyncio.TimeoutError, OSError, ConnectionError):
            pass
        finally:
            self._reader = None
            self._writer = None

    async def __aenter__(self) -> "SMTPSession":
        await self.open()
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.close()
