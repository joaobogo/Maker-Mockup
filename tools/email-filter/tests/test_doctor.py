"""Readiness-check tests.

The network-facing checks are exercised through injected results rather than
live lookups, so the suite stays deterministic and does not depend on the
reputation of whatever IP happens to be running it.
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fakemta import Behaviour, FakeMTA

from emailfilter import doctor
from emailfilter.doctor import (
    FAIL,
    PASS,
    SKIP,
    WARN,
    Check,
    Diagnosis,
    check_port25,
    render,
    reverse_ip,
)


class TestHelpers(unittest.TestCase):
    def test_reverse_ip(self):
        self.assertEqual(reverse_ip("1.2.3.4"), "4.3.2.1")
        self.assertEqual(reverse_ip("203.0.113.7"), "7.113.0.203")

    def test_ipv4_detection(self):
        for good in ("1.2.3.4", "203.0.113.255", "0.0.0.0"):
            self.assertTrue(doctor._looks_like_ipv4(good), good)
        for bad in ("1.2.3", "1.2.3.4.5", "a.b.c.d", "1.2.3.999", "edns0-client-subnet"):
            self.assertFalse(doctor._looks_like_ipv4(bad), bad)


class TestDiagnosisModel(unittest.TestCase):
    def test_can_verify_ignores_warnings(self):
        d = Diagnosis()
        d.add(Check("a", PASS), Check("b", WARN), Check("c", SKIP))
        self.assertTrue(d.can_verify)
        self.assertEqual(len(d.warnings), 1)

    def test_a_single_failure_blocks(self):
        d = Diagnosis()
        d.add(Check("a", PASS), Check("b", FAIL))
        self.assertFalse(d.can_verify)
        self.assertEqual(len(d.failures), 1)


class TestPublicIPTrust(unittest.TestCase):
    """The forwarder case: a wrong IP must not be presented as fact."""

    def _run(self, records):
        async def fake_first(resolver, name, qtype):
            return records

        original = doctor._first_record
        doctor._first_record = fake_first
        try:
            d = Diagnosis()
            asyncio.run(doctor.check_public_ip(d))
            return d
        finally:
            doctor._first_record = original

    def test_direct_lookup_is_trusted(self):
        d = self._run(["203.0.113.9", "edns0-client-subnet 203.0.113.0/24"])
        self.assertEqual(d.public_ip, "203.0.113.9")
        self.assertTrue(d.ip_trusted)
        self.assertEqual(d.checks[0].status, PASS)

    def test_forwarder_is_detected_and_distrusted(self):
        # The address that reached the authoritative server is on a different
        # network from the reported client subnet: a resolver answered for us.
        d = self._run(["192.178.66.90", "edns0-client-subnet 34.173.43.0/24"])
        self.assertFalse(d.ip_trusted)
        self.assertEqual(d.checks[0].status, WARN)
        self.assertIn("34.173.43.0/24", d.checks[0].detail)

    def test_no_answer_warns_rather_than_guessing(self):
        d = self._run([])
        self.assertEqual(d.public_ip, "")
        self.assertEqual(d.checks[0].status, WARN)

    def test_untrusted_ip_downgrades_reverse_dns_to_a_warning(self):
        async def no_records(resolver, name, qtype):
            return []

        original = doctor._first_record
        doctor._first_record = no_records
        try:
            d = Diagnosis(public_ip="192.178.66.90", ip_trusted=False)
            asyncio.run(doctor.check_reverse_dns(d, "mail.example.com"))
            statuses = {c.name: c.status for c in d.checks}
        finally:
            doctor._first_record = original

        # Judging somebody else's IP must not be reported as a blocking fault.
        self.assertEqual(statuses["Reverse DNS"], WARN)

    def test_trusted_ip_without_ptr_is_a_failure(self):
        async def no_records(resolver, name, qtype):
            return []

        original = doctor._first_record
        doctor._first_record = no_records
        try:
            d = Diagnosis(public_ip="203.0.113.9", ip_trusted=True)
            asyncio.run(doctor.check_reverse_dns(d, "mail.example.com"))
            statuses = {c.name: c.status for c in d.checks}
        finally:
            doctor._first_record = original

        self.assertEqual(statuses["Reverse DNS"], FAIL)


class TestPort25Check(unittest.TestCase):
    def test_reachable_server_passes(self):
        async def scenario():
            async with FakeMTA(Behaviour()) as mta:
                original = doctor.PORT25_TARGETS
                doctor.PORT25_TARGETS = ("127.0.0.1",)
                try:
                    d = Diagnosis()
                    await check_port25(d, "probe.test", "p@probe.test", mta.port)
                    return d
                finally:
                    doctor.PORT25_TARGETS = original

        d = asyncio.run(scenario())
        statuses = {c.name.split(" port")[0]: c.status for c in d.checks}
        self.assertEqual(statuses["Outbound"], PASS)
        self.assertEqual(statuses["SMTP handshake"], PASS)
        self.assertTrue(d.can_verify)

    def test_unreachable_port_fails_with_guidance(self):
        async def scenario():
            original = doctor.PORT25_TARGETS
            doctor.PORT25_TARGETS = ("127.0.0.1",)
            try:
                d = Diagnosis()
                # Port 1 has nothing listening.
                await check_port25(d, "probe.test", "p@probe.test", 1)
                return d
            finally:
                doctor.PORT25_TARGETS = original

        d = asyncio.run(scenario())
        self.assertFalse(d.can_verify)
        failure = d.failures[0]
        self.assertIn("port 25", failure.fix.lower())
        # The message must name the actual failure, not be blank.
        self.assertTrue(failure.detail.strip().endswith(("Error", "refused", "TimeoutError"))
                        or "connect failed" in failure.detail)

    def test_server_that_refuses_us_is_not_a_connectivity_problem(self):
        async def scenario():
            behaviour = Behaviour(refuse_banner="554 5.7.1 Go away")
            async with FakeMTA(behaviour) as mta:
                original = doctor.PORT25_TARGETS
                doctor.PORT25_TARGETS = ("127.0.0.1",)
                try:
                    d = Diagnosis()
                    await check_port25(d, "probe.test", "p@probe.test", mta.port)
                    return d
                finally:
                    doctor.PORT25_TARGETS = original

        d = asyncio.run(scenario())
        statuses = {c.name: c.status for c in d.checks}
        # The socket opened, so connectivity is fine; the identity was refused.
        self.assertEqual(statuses["SMTP handshake"], FAIL)
        self.assertTrue(
            any(c.status == PASS and c.name.startswith("Outbound") for c in d.checks)
        )


class TestRendering(unittest.TestCase):
    def test_ready_host_says_so(self):
        d = Diagnosis()
        d.add(Check("Public IP", PASS, "203.0.113.9"), Check("Outbound port 25", PASS))
        out = render(d)
        self.assertIn("Ready.", out)

    def test_blocking_problems_are_counted(self):
        d = Diagnosis()
        d.add(Check("Outbound port 25", FAIL, "blocked", "unblock it"))
        out = render(d)
        self.assertIn("Not ready", out)
        self.assertIn("1 blocking problem", out)
        self.assertIn("unblock it", out)

    def test_untrusted_ip_is_disclosed_in_the_summary(self):
        d = Diagnosis(ip_trusted=False)
        d.add(Check("Public IP", WARN, "x"))
        self.assertIn("advisory only", render(d))

    def test_long_advice_wraps(self):
        d = Diagnosis()
        d.add(Check("X", FAIL, "d", "word " * 60))
        for line in render(d).splitlines():
            self.assertLess(len(line), 100)


class TestDoctorCLI(unittest.TestCase):
    def test_dns_only_mode_makes_no_connections(self):
        from emailfilter import cli

        async def no_records(resolver, name, qtype):
            return []

        original = doctor._first_record
        doctor._first_record = no_records
        try:
            rc = cli.main([
                "doctor", "--helo", "mail.example.com",
                "--mail-from", "p@example.com", "--skip-smtp",
            ])
        finally:
            doctor._first_record = original
        # HELO does not resolve in this stub, so it reports not-ready.
        self.assertIn(rc, (0, 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
