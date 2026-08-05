"""SMTP probe tests, run against a scriptable local server."""

from __future__ import annotations

import asyncio
import csv
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fakemta import Behaviour, FakeMTA

from emailfilter import cli, smtp
from emailfilter.domaincache import DomainCache, DomainRecord
from emailfilter.smtp import (
    SMTP_ACCEPT_ALL,
    SMTP_BLOCKED,
    SMTP_DELIVERABLE,
    SMTP_SKIPPED,
    SMTP_TEMPORARY,
    SMTP_UNDELIVERABLE,
    Reply,
    SMTPSession,
)
from emailfilter.verify import (
    VerifyConfig,
    run_verification,
    _is_skipped,
)
from emailfilter.verifycache import ProbeRecord, VerifyCache

HELO = "probe.test"
SENDER = "probe@probe.test"


def run(coro):
    return asyncio.run(coro)


class TestReplyClassification(unittest.TestCase):
    def test_accept_is_deliverable(self):
        self.assertEqual(
            smtp.classify("rcpt", Reply(250, "2.1.5 Ok")), SMTP_DELIVERABLE
        )

    def test_enhanced_code_means_no_such_mailbox(self):
        for text in ["5.1.1 user unknown", "5.1.2 bad destination", "5.1.6 mailbox moved"]:
            with self.subTest(text=text):
                self.assertEqual(
                    smtp.classify("rcpt", Reply(550, text)), SMTP_UNDELIVERABLE
                )

    def test_plain_text_no_such_mailbox(self):
        for text in [
            "No such user here",
            "Recipient address rejected: user unknown in local recipient table",
            "invalid mailbox",
            "The email account that you tried to reach does not exist",
        ]:
            with self.subTest(text=text):
                self.assertEqual(
                    smtp.classify("rcpt", Reply(550, text)), SMTP_UNDELIVERABLE
                )

    def test_rejection_of_us_is_not_the_recipients_fault(self):
        # These all arrive as 5xx on RCPT but say nothing about the mailbox.
        for text in [
            "Your IP is blocked, see https://example.com/blocked",
            "5.7.1 Service unavailable; client host blocklisted",
            "Message rejected due to sender reputation",
            "Too many invalid recipients",
        ]:
            with self.subTest(text=text):
                self.assertEqual(smtp.classify("rcpt", Reply(550, text)), SMTP_BLOCKED)

    def test_bare_5xx_is_not_guessed_at(self):
        # Nothing to go on. Refusing to guess is the whole point: calling
        # this undeliverable would delete a real customer silently.
        self.assertEqual(smtp.classify("rcpt", Reply(550, "")), SMTP_BLOCKED)

    def test_4xx_is_temporary(self):
        self.assertEqual(
            smtp.classify("rcpt", Reply(450, "4.2.0 greylisted, try later")),
            SMTP_TEMPORARY,
        )
        self.assertEqual(smtp.classify("rcpt", Reply(421, "too busy")), SMTP_TEMPORARY)

    def test_pre_recipient_stages_never_blame_the_recipient(self):
        for stage in ("connect", "ehlo", "mail_from"):
            with self.subTest(stage=stage):
                self.assertEqual(
                    smtp.classify(stage, Reply(550, "5.1.1 user unknown")),
                    SMTP_BLOCKED,
                )
                self.assertEqual(
                    smtp.classify(stage, Reply(421, "busy")), SMTP_TEMPORARY
                )

    def test_random_local_part_is_random_and_plausible(self):
        a, b = smtp.random_local_part(), smtp.random_local_part()
        self.assertNotEqual(a, b)
        self.assertTrue(a.isalnum())


class TestSMTPSession(unittest.TestCase):
    def test_requires_identity(self):
        with self.assertRaises(ValueError):
            SMTPSession("h", helo="", mail_from=SENDER)
        with self.assertRaises(ValueError):
            SMTPSession("h", helo=HELO, mail_from="")

    def test_probe_known_and_unknown_recipients(self):
        async def scenario():
            behaviour = Behaviour(valid={"real@acme.test"})
            async with FakeMTA(behaviour) as mta:
                session = SMTPSession(
                    "127.0.0.1", port=mta.port, helo=HELO, mail_from=SENDER
                )
                await session.open()
                good = await session.probe("real@acme.test")
                bad = await session.probe("ghost@acme.test")
                await session.close()
                return good, bad, behaviour

        good, bad, behaviour = run(scenario())
        self.assertEqual(smtp.classify(*good), SMTP_DELIVERABLE)
        self.assertEqual(smtp.classify(*bad), SMTP_UNDELIVERABLE)
        self.assertEqual(behaviour.rcpt_log, ["real@acme.test", "ghost@acme.test"])

    def test_never_sends_data(self):
        """The client has no code path that can deliver a message."""

        async def scenario():
            behaviour = Behaviour(valid={"real@acme.test"})
            async with FakeMTA(behaviour) as mta:
                session = SMTPSession(
                    "127.0.0.1", port=mta.port, helo=HELO, mail_from=SENDER
                )
                await session.open()
                for i in range(5):
                    await session.probe(f"user{i}@acme.test")
                await session.close()
                return behaviour

        self.assertFalse(run(scenario()).saw_data)

    def test_multiline_greeting_is_parsed(self):
        async def scenario():
            behaviour = Behaviour(
                valid={"real@acme.test"},
                ehlo_reply="250-fake.test greets you\r\n250-PIPELINING\r\n250-SIZE 1000\r\n250 8BITMIME",
            )
            async with FakeMTA(behaviour) as mta:
                session = SMTPSession(
                    "127.0.0.1", port=mta.port, helo=HELO, mail_from=SENDER
                )
                reply = await session.open()
                result = await session.probe("real@acme.test")
                await session.close()
                return reply, result

        reply, result = run(scenario())
        self.assertEqual(reply.code, 250)
        self.assertEqual(smtp.classify(*result), SMTP_DELIVERABLE)

    def test_connection_refused_at_banner(self):
        async def scenario():
            behaviour = Behaviour(refuse_banner="554 5.7.1 Go away")
            async with FakeMTA(behaviour) as mta:
                session = SMTPSession(
                    "127.0.0.1", port=mta.port, helo=HELO, mail_from=SENDER
                )
                reply = await session.open()
                await session.close()
                return reply

        reply = run(scenario())
        self.assertEqual(reply.code, 554)
        self.assertEqual(smtp.classify("connect", reply), SMTP_BLOCKED)

    def test_session_reuse_across_recipients(self):
        async def scenario():
            behaviour = Behaviour(valid={f"u{i}@acme.test" for i in range(10)})
            async with FakeMTA(behaviour) as mta:
                session = SMTPSession(
                    "127.0.0.1", port=mta.port, helo=HELO, mail_from=SENDER
                )
                await session.open()
                for i in range(10):
                    await session.probe(f"u{i}@acme.test")
                await session.close()
                return behaviour

        behaviour = run(scenario())
        self.assertEqual(len(behaviour.rcpt_log), 10)
        self.assertEqual(behaviour.session_count, 1, "should reuse one connection")

    def test_unreachable_host_raises(self):
        async def scenario():
            session = SMTPSession(
                "127.0.0.1", port=1, helo=HELO, mail_from=SENDER, timeout=2.0
            )
            with self.assertRaises(smtp.SMTPError):
                await session.open()

        run(scenario())


class _VerifyHarness(unittest.TestCase):
    """Shared setup: a fake MTA plus caches wired to point at it."""

    def _verify(self, behaviour, emails, domain="acme.test", **config_kwargs):
        async def scenario():
            async with FakeMTA(behaviour) as mta:
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                root = Path(tmp.name)

                domains = DomainCache(root / "d.sqlite")
                domains.put_many(
                    [DomainRecord(domain, "mx_ok", "127.0.0.1", "NOERROR")]
                )
                verify_cache = VerifyCache(root / "v.sqlite")
                verify_cache.enqueue((e, domain) for e in emails)

                config = VerifyConfig(
                    helo=HELO,
                    mail_from=SENDER,
                    port=mta.port,
                    probe_delay=0.0,
                    timeout=5.0,
                    **config_kwargs,
                )
                stats = await run_verification(verify_cache, domains, config)
                results = {r.email: r for r in verify_cache.iter_records()}
                policy = verify_cache.get_policy(domain)
                domains.close()
                verify_cache.close()
                return stats, results, policy

        return run(scenario())


class TestDomainVerification(_VerifyHarness):
    def test_splits_real_from_missing_mailboxes(self):
        behaviour = Behaviour(valid={"real@acme.test", "also@acme.test"})
        emails = ["real@acme.test", "also@acme.test", "ghost@acme.test"]
        stats, results, policy = self._verify(behaviour, emails)

        self.assertEqual(results["real@acme.test"].status, SMTP_DELIVERABLE)
        self.assertEqual(results["also@acme.test"].status, SMTP_DELIVERABLE)
        self.assertEqual(results["ghost@acme.test"].status, SMTP_UNDELIVERABLE)
        self.assertEqual(stats.statuses[SMTP_DELIVERABLE], 2)
        self.assertIsNotNone(policy)
        self.assertFalse(policy[0], "domain should not be flagged catch-all")

    def test_catch_all_domain_yields_no_false_positives(self):
        # The whole trap this stage exists to avoid: a domain that accepts
        # every recipient would otherwise report 100% deliverable.
        behaviour = Behaviour(accept_all=True)
        emails = ["anyone@acme.test", "nobody@acme.test"]
        stats, results, policy = self._verify(behaviour, emails)

        self.assertTrue(policy[0], "domain should be flagged catch-all")
        for email in emails:
            self.assertEqual(results[email].status, SMTP_ACCEPT_ALL)
        self.assertEqual(stats.statuses[SMTP_DELIVERABLE], 0)
        self.assertEqual(stats.catch_all_domains, 1)

    def test_catch_all_probe_costs_one_extra_recipient(self):
        async def scenario():
            behaviour = Behaviour(accept_all=True)
            async with FakeMTA(behaviour) as mta:
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                root = Path(tmp.name)
                domains = DomainCache(root / "d.sqlite")
                domains.put_many([DomainRecord("acme.test", "mx_ok", "127.0.0.1")])
                cache = VerifyCache(root / "v.sqlite")
                cache.enqueue([("a@acme.test", "acme.test")])
                config = VerifyConfig(
                    helo=HELO, mail_from=SENDER, port=mta.port, probe_delay=0.0
                )
                await run_verification(cache, domains, config)
                domains.close()
                cache.close()
                return behaviour

        behaviour = run(scenario())
        # Exactly one probe: the random control address. Once it is accepted
        # there is no point probing the real one.
        self.assertEqual(len(behaviour.rcpt_log), 1)
        self.assertTrue(behaviour.rcpt_log[0].startswith("zz"))

    def test_greylisting_is_temporary_not_undeliverable(self):
        behaviour = Behaviour(
            unknown_reply="450 4.7.1 Greylisted, try again later",
            forced_rcpt_reply="450 4.7.1 Greylisted, try again later",
        )
        emails = ["a@acme.test", "b@acme.test"]
        _, results, _ = self._verify(behaviour, emails)
        for email in emails:
            self.assertEqual(results[email].status, SMTP_TEMPORARY)

    def test_blocked_connection_never_marks_addresses_undeliverable(self):
        behaviour = Behaviour(refuse_banner="554 5.7.1 Your IP is blocked")
        emails = ["a@acme.test", "b@acme.test"]
        _, results, _ = self._verify(behaviour, emails)
        for email in emails:
            self.assertNotEqual(results[email].status, SMTP_UNDELIVERABLE)
            self.assertEqual(results[email].status, SMTP_TEMPORARY)

    def test_dropped_connection_mid_run_leaves_rest_undetermined(self):
        behaviour = Behaviour(
            valid={f"u{i}@acme.test" for i in range(6)}, drop_after_rcpts=2
        )
        emails = [f"u{i}@acme.test" for i in range(6)]
        _, results, _ = self._verify(behaviour, emails)
        statuses = [results[e].status for e in emails]
        self.assertIn(SMTP_DELIVERABLE, statuses)
        self.assertNotIn(SMTP_UNDELIVERABLE, statuses)

    def test_domain_without_mx_is_not_probed(self):
        async def scenario():
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            root = Path(tmp.name)
            domains = DomainCache(root / "d.sqlite")
            cache = VerifyCache(root / "v.sqlite")
            cache.enqueue([("a@nomx.test", "nomx.test")])
            config = VerifyConfig(helo=HELO, mail_from=SENDER, probe_delay=0.0)
            await run_verification(cache, domains, config)
            record = cache.get("a@nomx.test")
            domains.close()
            cache.close()
            return record

        record = run(scenario())
        self.assertEqual(record.status, "unknown")
        self.assertIn("no mail exchanger", record.text)

    def test_session_recycles_after_probe_limit(self):
        behaviour = Behaviour(valid={f"u{i}@acme.test" for i in range(9)})
        emails = [f"u{i}@acme.test" for i in range(9)]
        self._verify(behaviour, emails, max_probes_per_session=3)
        # 9 recipients plus the catch-all control probe, at 3 per session.
        self.assertGreaterEqual(behaviour.session_count, 3)
        self.assertEqual(len(behaviour.rcpt_log), 10)


class TestSkipPolicy(unittest.TestCase):
    def test_matches_on_substring(self):
        self.assertEqual(_is_skipped(["mta5.am0.yahoodns.net"], ("yahoodns.net",)), "yahoodns.net")
        self.assertEqual(_is_skipped(["aspmx.l.google.com"], ("yahoodns.net",)), "")

    def test_default_patterns_load(self):
        from emailfilter.verify import default_skip_patterns

        self.assertIn("yahoodns.net", default_skip_patterns())

    def test_skipped_domains_are_not_probed(self):
        async def scenario():
            behaviour = Behaviour(accept_all=True)
            async with FakeMTA(behaviour) as mta:
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                root = Path(tmp.name)
                domains = DomainCache(root / "d.sqlite")
                domains.put_many(
                    [DomainRecord("acme.test", "mx_ok", "mta1.am0.yahoodns.net")]
                )
                cache = VerifyCache(root / "v.sqlite")
                cache.enqueue([("a@acme.test", "acme.test")])
                config = VerifyConfig(
                    helo=HELO, mail_from=SENDER, port=mta.port, probe_delay=0.0
                )
                await run_verification(cache, domains, config)
                record = cache.get("a@acme.test")
                domains.close()
                cache.close()
                return record, behaviour

        record, behaviour = run(scenario())
        self.assertEqual(record.status, SMTP_SKIPPED)
        self.assertEqual(behaviour.rcpt_log, [], "must not open a session at all")


class TestVerifyCache(unittest.TestCase):
    def _cache(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return VerifyCache(Path(tmp.name) / "v.sqlite")

    def test_enqueue_is_idempotent(self):
        cache = self._cache()
        self.assertEqual(cache.enqueue([("a@x.test", "x.test")]), 1)
        self.assertEqual(cache.enqueue([("a@x.test", "x.test")]), 0)
        self.assertEqual(len(cache), 1)

    def test_final_results_are_not_requeued(self):
        cache = self._cache()
        cache.enqueue([("a@x.test", "x.test"), ("b@x.test", "x.test")])
        cache.record_many([ProbeRecord("a@x.test", "x.test", SMTP_DELIVERABLE, 250, "ok")])
        pending = cache.pending_for_domain("x.test", max_attempts=2)
        self.assertEqual(pending, ["b@x.test"])

    def test_retryable_results_come_back(self):
        cache = self._cache()
        cache.enqueue([("a@x.test", "x.test")])
        cache.record_many([ProbeRecord("a@x.test", "x.test", SMTP_TEMPORARY, 450, "grey")])
        self.assertEqual(cache.pending_for_domain("x.test", max_attempts=2), ["a@x.test"])
        # ...but not forever.
        cache.record_many([ProbeRecord("a@x.test", "x.test", SMTP_TEMPORARY, 450, "grey")])
        self.assertEqual(cache.pending_for_domain("x.test", max_attempts=2), [])

    def test_domains_ordered_by_volume(self):
        cache = self._cache()
        cache.enqueue([("a@small.test", "small.test")])
        cache.enqueue([(f"u{i}@big.test", "big.test") for i in range(5)])
        self.assertEqual(cache.pending_domains(2)[0][0], "big.test")

    def test_policy_round_trip(self):
        cache = self._cache()
        self.assertIsNone(cache.get_policy("x.test"))
        cache.set_policy("x.test", catch_all=True, mx="mx.x.test", note="n")
        self.assertEqual(cache.get_policy("x.test")[0], True)
        self.assertEqual(cache.catch_all_domains(), {"x.test"})

    def test_resume_after_interruption(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "v.sqlite"

        first = VerifyCache(path)
        first.enqueue([(f"u{i}@x.test", "x.test") for i in range(4)])
        first.record_many(
            [ProbeRecord("u0@x.test", "x.test", SMTP_DELIVERABLE, 250, "ok")]
        )
        first.close()

        resumed = VerifyCache(path)
        self.assertEqual(len(resumed.pending_for_domain("x.test", 2)), 3)
        self.assertEqual(resumed.get("u0@x.test").status, SMTP_DELIVERABLE)
        resumed.close()


class _ThreadedMTA:
    """Runs a FakeMTA on its own event loop in a background thread.

    The CLI calls asyncio.run() internally, so the server cannot share its
    loop.
    """

    def __init__(self, behaviour: Behaviour):
        self.behaviour = behaviour
        self.port = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._mta: FakeMTA | None = None

    def __enter__(self) -> "_ThreadedMTA":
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


class TestVerifyCLI(unittest.TestCase):
    """Drives the real command line end to end against a live fake server."""

    def test_full_verify_run(self):
        behaviour = Behaviour(valid={"real@acme.test", "second@acme.test"})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)

        source = root / "verify.csv"
        source.write_text(
            "first_name,ef_email\n"
            "Real,real@acme.test\n"
            "Second,second@acme.test\n"
            "Ghost,ghost@acme.test\n",
            encoding="utf-8",
        )

        domain_cache_path = root / "d.sqlite"
        domains = DomainCache(domain_cache_path)
        domains.put_many([DomainRecord("acme.test", "mx_ok", "127.0.0.1", "NOERROR")])
        domains.close()

        with _ThreadedMTA(behaviour) as mta:
            rc = cli.main([
                "verify", str(source),
                "-o", str(root / "smtp"),
                "--helo", HELO,
                "--mail-from", SENDER,
                "--cache", str(domain_cache_path),
                "--verify-cache", str(root / "v.sqlite"),
                "--port", str(mta.port),
                "--probe-delay", "0",
                "--rounds", "1",
                "--skip-preflight",
            ])

        self.assertEqual(rc, 0)
        out = root / "smtp"

        def rows(name):
            with open(out / name, encoding="utf-8", newline="") as handle:
                return list(csv.DictReader(handle))

        deliverable = rows("deliverable.csv")
        undeliverable = rows("undeliverable.csv")

        self.assertEqual(
            {r["ef_email"] for r in deliverable},
            {"real@acme.test", "second@acme.test"},
        )
        self.assertEqual({r["ef_email"] for r in undeliverable}, {"ghost@acme.test"})
        # Original columns survive.
        self.assertEqual(deliverable[0]["first_name"], "Real")
        self.assertEqual(deliverable[0]["ef_smtp_status"], "deliverable")

        report = json.loads((out / "smtp-report.json").read_text())
        self.assertEqual(report["statuses"]["deliverable"], 2)
        self.assertEqual(report["statuses"]["undeliverable"], 1)
        self.assertFalse(behaviour.saw_data, "the CLI must never send a message")

    def test_catch_all_domain_reports_nothing_deliverable(self):
        behaviour = Behaviour(accept_all=True)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)

        source = root / "verify.csv"
        source.write_text(
            "ef_email\na@acme.test\nb@acme.test\n", encoding="utf-8"
        )
        domains = DomainCache(root / "d.sqlite")
        domains.put_many([DomainRecord("acme.test", "mx_ok", "127.0.0.1")])
        domains.close()

        with _ThreadedMTA(behaviour) as mta:
            rc = cli.main([
                "verify", str(source), "-o", str(root / "smtp"),
                "--helo", HELO, "--mail-from", SENDER,
                "--cache", str(root / "d.sqlite"),
                "--verify-cache", str(root / "v.sqlite"),
                "--port", str(mta.port), "--probe-delay", "0",
                "--rounds", "1", "--skip-preflight",
            ])
        self.assertEqual(rc, 0)

        with open(root / "smtp" / "deliverable.csv", encoding="utf-8") as handle:
            self.assertEqual(len(list(csv.DictReader(handle))), 0)
        with open(root / "smtp" / "undetermined.csv", encoding="utf-8") as handle:
            undetermined = list(csv.DictReader(handle))
        self.assertEqual(len(undetermined), 2)
        self.assertTrue(all(r["ef_smtp_status"] == "accept_all" for r in undetermined))

    def test_missing_identity_is_rejected(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        source = root / "v.csv"
        source.write_text("ef_email\na@acme.test\n", encoding="utf-8")

        with self.assertRaises(SystemExit):
            cli.main(["verify", str(source), "--mail-from", SENDER])


if __name__ == "__main__":
    unittest.main(verbosity=2)
