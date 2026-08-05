"""A scriptable SMTP server for testing the probe client.

Real mail exchangers misbehave in specific, well-known ways -- greylisting,
throttling mid-session, dropping the connection after one recipient,
accepting every recipient regardless. Testing against live servers would be
slow, non-deterministic and rude, so the behaviours are reproduced here
instead and each one gets a test.

The server understands exactly the commands the probe client sends. It has
no DATA handling because the client never sends DATA.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field


@dataclass
class Behaviour:
    """How this fake server should respond."""

    # Recipients that exist. Ignored when accept_all is set.
    valid: set[str] = field(default_factory=set)
    accept_all: bool = False
    banner: str = "220 fake.test ESMTP ready"
    ehlo_reply: str = "250-fake.test\r\n250-SIZE 10240000\r\n250 HELP"
    mail_from_reply: str = "250 2.1.0 Ok"
    # Reply used for a recipient that does not exist.
    unknown_reply: str = "550 5.1.1 <{rcpt}>: Recipient address rejected: User unknown"
    # Force every RCPT to this reply, whatever the recipient.
    forced_rcpt_reply: str | None = None
    # Close the connection abruptly after this many RCPTs (0 disables).
    drop_after_rcpts: int = 0
    # Refuse the connection at the banner.
    refuse_banner: str | None = None
    # Delay before the banner, to exercise timeouts.
    banner_delay: float = 0.0
    # Count of RCPTs seen, for assertions.
    rcpt_log: list[str] = field(default_factory=list)
    session_count: int = 0
    # True if the client ever sent DATA. Must stay False.
    saw_data: bool = False


class FakeMTA:
    def __init__(self, behaviour: Behaviour):
        self.behaviour = behaviour
        self.server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def __aenter__(self) -> "FakeMTA":
        await self.start()
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.stop()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        b = self.behaviour
        b.session_count += 1
        rcpts_this_session = 0

        async def send(line: str) -> None:
            writer.write(line.encode("latin-1") + b"\r\n")
            await writer.drain()

        try:
            if b.banner_delay:
                await asyncio.sleep(b.banner_delay)
            if b.refuse_banner:
                await send(b.refuse_banner)
                writer.close()
                return
            await send(b.banner)

            while True:
                raw = await reader.readline()
                if not raw:
                    return
                line = raw.decode("latin-1").rstrip("\r\n")
                upper = line.upper()

                if upper.startswith(("EHLO", "HELO")):
                    await send(b.ehlo_reply)
                elif upper.startswith("MAIL FROM"):
                    await send(b.mail_from_reply)
                elif upper.startswith("RCPT TO"):
                    rcpt = line.split(":", 1)[1].strip().strip("<>") if ":" in line else ""
                    b.rcpt_log.append(rcpt)
                    rcpts_this_session += 1

                    if b.forced_rcpt_reply is not None:
                        await send(b.forced_rcpt_reply.format(rcpt=rcpt))
                    elif b.accept_all or rcpt in b.valid:
                        await send("250 2.1.5 Ok")
                    else:
                        await send(b.unknown_reply.format(rcpt=rcpt))

                    if b.drop_after_rcpts and rcpts_this_session >= b.drop_after_rcpts:
                        writer.close()
                        return
                elif upper.startswith("RSET"):
                    await send("250 2.0.0 Ok")
                elif upper.startswith("QUIT"):
                    await send("221 2.0.0 Bye")
                    writer.close()
                    return
                elif upper.startswith("DATA"):
                    # The probe client must never reach here.
                    b.saw_data = True
                    await send("554 5.5.1 Error: no")
                else:
                    await send("500 5.5.2 Command unrecognized")
        except (ConnectionError, asyncio.IncompleteReadError, OSError):
            return
        finally:
            try:
                writer.close()
            except OSError:
                pass


class ThreadedMTA:
    """Runs a FakeMTA on its own event loop in a background thread.

    Needed whenever the code under test calls asyncio.run() itself, since the
    server cannot then share its loop.
    """

    def __init__(self, behaviour: Behaviour):
        self.behaviour = behaviour
        self.port = 0
        self._loop = None
        self._thread = None
        self._mta = None

    def __enter__(self) -> "ThreadedMTA":
        import threading

        ready = threading.Event()

        def serve() -> None:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
            self._mta = FakeMTA(self.behaviour)
            self.port = self._loop.run_until_complete(self._mta.start())
            ready.set()
            self._loop.run_forever()

        self._thread = threading.Thread(target=serve, daemon=True)
        self._thread.start()
        ready.wait(10)
        return self

    def __exit__(self, *exc_info) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)
