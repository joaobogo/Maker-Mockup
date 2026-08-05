"""Test suite. Standard library only: python -m unittest discover -s tests"""

from __future__ import annotations

import asyncio
import csv
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from emailfilter import classify, dnsclient, domaincache, report, scoring, syntax
from emailfilter.pipeline import Pipeline, RunConfig, resolve_email_column, sniff_delimiter
from emailfilter.resolve import (
    STATUS_MX_OK,
    STATUS_NULL_MX,
    STATUS_NXDOMAIN,
    STATUS_UNKNOWN,
)


class TestSyntax(unittest.TestCase):
    def test_accepts_ordinary_addresses(self):
        for address in [
            "jane@example.com",
            "jane.doe@sub.example.co.uk",
            "j+tag@example.io",
            "a@b.co",
            "user_name-1@example-host.com",
            "o'brien@example.com",
        ]:
            with self.subTest(address=address):
                self.assertTrue(syntax.validate(address).ok, address)

    def test_rejects_malformed_addresses(self):
        cases = {
            "": syntax.R_EMPTY,
            "nobody": syntax.R_NO_AT,
            "a@@b.com": syntax.R_MULTI_AT,
            "@example.com": syntax.R_LOCAL_EMPTY,
            "jane@": syntax.R_DOMAIN_EMPTY,
            ".jane@example.com": syntax.R_LOCAL_DOT_EDGE,
            "jane.@example.com": syntax.R_LOCAL_DOT_EDGE,
            "ja..ne@example.com": syntax.R_LOCAL_DOUBLE_DOT,
            "jane doe@example.com": syntax.R_WHITESPACE,
            "jane@localhost": syntax.R_DOMAIN_NO_DOT,
            "jane@example.c0m": syntax.R_DOMAIN_BAD_TLD,
            "jane@-example.com": syntax.R_DOMAIN_BAD_LABEL,
            "jane@example..com": syntax.R_DOMAIN_BAD_LABEL,
            "jane@[192.168.0.1]": syntax.R_DOMAIN_IP_LITERAL,
            "ja\tne@example.com": syntax.R_CONTROL,
        }
        for address, expected in cases.items():
            with self.subTest(address=address):
                result = syntax.validate(address)
                self.assertFalse(result.ok, address)
                self.assertEqual(result.reason, expected, address)

    def test_length_limits(self):
        self.assertFalse(syntax.validate("a" * 65 + "@example.com").ok)
        self.assertTrue(syntax.validate("a" * 64 + "@example.com").ok)

    def test_normalises_scraped_wrappers(self):
        cases = {
            "  Jane@Example.COM  ": "jane@example.com",
            "mailto:jane@example.com": "jane@example.com",
            "Jane Doe <jane@example.com>": "jane@example.com",
            "jane@example.com.": "jane@example.com",
            "jane@example.com,": "jane@example.com",
            "<jane@example.com>": "jane@example.com",
            "jane@example.com ": "jane@example.com",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                result = syntax.validate(raw)
                self.assertTrue(result.ok, raw)
                self.assertEqual(result.email, expected)

    def test_local_part_case_preserved_when_requested(self):
        result = syntax.validate("Jane@Example.com", lowercase_local=False)
        self.assertEqual(result.email, "Jane@example.com")

    def test_internationalised_domain_is_punycoded(self):
        result = syntax.validate("jane@bücher.de")
        self.assertTrue(result.ok)
        self.assertEqual(result.domain, "xn--bcher-kva.de")

    def test_already_punycoded_domain_survives(self):
        self.assertTrue(syntax.validate("jane@xn--bcher-kva.de").ok)

    def test_dedupe_key_modes(self):
        plain = syntax.dedupe_key("j.doe+news", "gmail.com")
        self.assertEqual(plain, "j.doe+news@gmail.com")
        aggressive = syntax.dedupe_key("j.doe+news", "googlemail.com", aggressive=True)
        self.assertEqual(aggressive, "jdoe@gmail.com")
        self.assertEqual(
            syntax.dedupe_key("jdoe", "gmail.com", aggressive=True), aggressive
        )


class TestClassify(unittest.TestCase):
    def test_known_lists_loaded(self):
        self.assertGreater(len(classify.disposable_domains()), 1000)
        self.assertIn("mailinator.com", classify.disposable_domains())
        self.assertIn("gmail.com", classify.free_providers())
        self.assertIn("info", classify.role_local_parts())

    def test_edit_distance(self):
        self.assertTrue(classify.damerau_levenshtein_within("gmial.com", "gmail.com"))
        self.assertTrue(classify.damerau_levenshtein_within("gmai.com", "gmail.com"))
        self.assertTrue(classify.damerau_levenshtein_within("gmaill.com", "gmail.com"))
        self.assertTrue(classify.damerau_levenshtein_within("gmatl.com", "gmail.com"))
        self.assertFalse(classify.damerau_levenshtein_within("hotmail.com", "gmail.com"))
        self.assertFalse(classify.damerau_levenshtein_within("acme.com", "gmail.com"))

    def test_typo_suggestions(self):
        self.assertEqual(classify.suggest_domain("gmial.com"), "gmail.com")
        self.assertEqual(classify.suggest_domain("hotmial.com"), "hotmail.com")
        self.assertEqual(classify.suggest_domain("gmail.com"), "")
        self.assertEqual(classify.suggest_domain("acmecorp.com"), "")

    def test_classification_flags(self):
        result = classify.classify("info", "mailinator.com")
        self.assertTrue(result.is_disposable)
        self.assertTrue(result.is_role)
        self.assertIn("disposable", result.flags)
        self.assertIn("role", result.flags)

    def test_plus_tag_does_not_hide_role_account(self):
        self.assertTrue(classify.classify("sales+eu", "acme.com").is_role)


class TestDNSWireFormat(unittest.TestCase):
    def test_name_round_trip(self):
        encoded = dnsclient.encode_name("mail.example.com")
        decoded, offset = dnsclient.parse_name(encoded, 0)
        self.assertEqual(decoded, "mail.example.com")
        self.assertEqual(offset, len(encoded))

    def test_rejects_oversized_label(self):
        with self.assertRaises(ValueError):
            dnsclient.encode_name("a" * 64 + ".com")

    def test_query_header(self):
        query = dnsclient.build_query(0x1234, "example.com", dnsclient.QTYPE_MX)
        qid, flags, qdcount, ancount, _, _ = struct.unpack("!HHHHHH", query[:12])
        self.assertEqual(qid, 0x1234)
        self.assertEqual(flags, 0x0100)  # recursion desired
        self.assertEqual(qdcount, 1)
        self.assertEqual(ancount, 0)

    @staticmethod
    def _response(qname: str, qtype: int, answers: list[tuple[int, bytes]], rcode: int = 0,
                  truncated: bool = False) -> bytes:
        flags = 0x8180 | rcode | (0x0200 if truncated else 0)
        out = bytearray(struct.pack("!HHHHHH", 1, flags, 1, len(answers), 0, 0))
        out += dnsclient.encode_name(qname) + struct.pack("!HH", qtype, 1)
        for rtype, rdata in answers:
            out += dnsclient.encode_name(qname)
            out += struct.pack("!HHIH", rtype, 1, 300, len(rdata))
            out += rdata
        return bytes(out)

    def test_parses_mx_sorted_by_preference(self):
        rdata_low = struct.pack("!H", 10) + dnsclient.encode_name("mx2.example.com")
        rdata_high = struct.pack("!H", 5) + dnsclient.encode_name("mx1.example.com")
        packet = self._response(
            "example.com",
            dnsclient.QTYPE_MX,
            [(dnsclient.QTYPE_MX, rdata_low), (dnsclient.QTYPE_MX, rdata_high)],
        )
        answer = dnsclient.parse_response(packet, dnsclient.QTYPE_MX)
        self.assertEqual(answer.rcode, dnsclient.RCODE_NOERROR)
        self.assertEqual(answer.records, ["5 mx1.example.com", "10 mx2.example.com"])

    def test_parses_a_record(self):
        packet = self._response(
            "example.com", dnsclient.QTYPE_A, [(dnsclient.QTYPE_A, bytes([93, 184, 216, 34]))]
        )
        answer = dnsclient.parse_response(packet, dnsclient.QTYPE_A)
        self.assertEqual(answer.records, ["93.184.216.34"])

    def test_parses_aaaa_record(self):
        rdata = bytes.fromhex("20010db8000000000000000000000001")
        packet = self._response(
            "example.com", dnsclient.QTYPE_AAAA, [(dnsclient.QTYPE_AAAA, rdata)]
        )
        answer = dnsclient.parse_response(packet, dnsclient.QTYPE_AAAA)
        self.assertEqual(answer.records, ["2001:db8:0:0:0:0:0:1"])

    def test_nxdomain_and_truncation_flags(self):
        packet = self._response("nope.example", dnsclient.QTYPE_MX, [], rcode=3)
        answer = dnsclient.parse_response(packet, dnsclient.QTYPE_MX)
        self.assertEqual(answer.rcode, dnsclient.RCODE_NXDOMAIN)
        self.assertEqual(answer.rcode_name, "NXDOMAIN")

        packet = self._response("x.example", dnsclient.QTYPE_MX, [], truncated=True)
        self.assertTrue(dnsclient.parse_response(packet, dnsclient.QTYPE_MX).truncated)

    def test_compression_pointer_loop_is_caught(self):
        # A pointer at offset 12 that points back at itself.
        buf = bytearray(struct.pack("!HHHHHH", 1, 0x8180, 0, 0, 0, 0))
        buf += struct.pack("!H", 0xC00C)
        with self.assertRaises(dnsclient.DNSFormatError):
            dnsclient.parse_name(bytes(buf), 12)

    def test_short_message_rejected(self):
        with self.assertRaises(dnsclient.DNSFormatError):
            dnsclient.parse_response(b"\x00\x01", dnsclient.QTYPE_MX)


class TestCrossTalkGuard(unittest.TestCase):
    """The reply-matching rules that keep a stale answer off the wrong query."""

    def _packet(self, qname, qtype):
        out = bytearray(struct.pack("!HHHHHH", 1, 0x8180, 1, 0, 0, 0))
        out += dnsclient.encode_name(qname) + struct.pack("!HH", qtype, 1)
        return bytes(out)

    def test_question_is_readable(self):
        packet = self._packet("Example.COM", dnsclient.QTYPE_MX)
        self.assertEqual(
            dnsclient.parse_question(packet), ("example.com", dnsclient.QTYPE_MX)
        )

    def test_unreadable_question_returns_none(self):
        self.assertIsNone(dnsclient.parse_question(b"\x00" * 4))
        # qdcount of zero: nothing to match against.
        self.assertIsNone(dnsclient.parse_question(struct.pack("!HHHHHH", 1, 0x8180, 0, 0, 0, 0)))

    def test_reply_for_another_question_is_not_delivered(self):
        # Regression: message IDs are recycled, so a reply that arrives after
        # its query timed out can land on whichever query inherited the ID.
        # Delivering an A answer to a waiting MX query made the domain look
        # like it had no mail exchanger.
        protocol = dnsclient._UDPProtocol()
        loop = asyncio.new_event_loop()
        try:
            future = loop.create_future()
            protocol.pending[1] = dnsclient._Pending(
                "wanted.com", dnsclient.QTYPE_MX, future
            )

            protocol.datagram_received(self._packet("other.com", dnsclient.QTYPE_MX), None)
            self.assertFalse(future.done(), "wrong name was accepted")

            protocol.datagram_received(self._packet("wanted.com", dnsclient.QTYPE_A), None)
            self.assertFalse(future.done(), "wrong record type was accepted")

            self.assertEqual(protocol.mismatched, 2)

            protocol.datagram_received(self._packet("wanted.com", dnsclient.QTYPE_MX), None)
            self.assertTrue(future.done(), "matching reply was not delivered")
            self.assertNotIn(1, protocol.pending)
        finally:
            loop.close()


class TestAdaptiveRateLimiter(unittest.TestCase):
    def test_backs_off_under_sustained_pressure(self):
        limiter = dnsclient.AdaptiveRateLimiter(100.0, window=10, high_watermark=0.15)
        for _ in range(10):
            limiter.record(True)
        self.assertLess(limiter.qps, 100.0)

    def test_speeds_up_when_clean(self):
        limiter = dnsclient.AdaptiveRateLimiter(100.0, window=10, low_watermark=0.05)
        for _ in range(10):
            limiter.record(False)
        self.assertGreater(limiter.qps, 100.0)

    def test_holds_steady_inside_the_band(self):
        limiter = dnsclient.AdaptiveRateLimiter(
            100.0, window=10, low_watermark=0.05, high_watermark=0.15
        )
        limiter.record(True)
        for _ in range(9):
            limiter.record(False)
        self.assertEqual(limiter.qps, 100.0)
        self.assertEqual(limiter.adjustments, 0)

    def test_respects_floor_and_ceiling(self):
        low = dnsclient.AdaptiveRateLimiter(100.0, min_qps=50.0, window=2)
        for _ in range(40):
            low.record(True)
        self.assertGreaterEqual(low.qps, 50.0)

        high = dnsclient.AdaptiveRateLimiter(100.0, max_qps=150.0, window=2)
        for _ in range(40):
            high.record(False)
        self.assertLessEqual(high.qps, 150.0)

    def test_pacing_actually_delays(self):
        async def exercise():
            limiter = dnsclient.AdaptiveRateLimiter(50.0)  # 20ms apart
            start = asyncio.get_running_loop().time()
            for _ in range(5):
                await limiter.acquire()
            return asyncio.get_running_loop().time() - start

        self.assertGreater(asyncio.run(exercise()), 0.05)


class TestScoring(unittest.TestCase):
    def setUp(self):
        self.policy = scoring.Policy()
        self.clean = classify.Classification()

    def _score(self, status, classification=None, policy=None):
        return scoring.score_address(
            syntax_ok=True,
            syntax_reason="",
            classification=classification or self.clean,
            domain_status=status,
            policy=policy or self.policy,
        )

    def test_live_domain_goes_to_verify(self):
        verdict = self._score(STATUS_MX_OK)
        self.assertEqual(verdict.bucket, scoring.BUCKET_VERIFY)
        self.assertGreaterEqual(verdict.score, 70)

    def test_dead_domains_rejected(self):
        for status in (STATUS_NXDOMAIN, STATUS_NULL_MX):
            self.assertEqual(self._score(status).bucket, scoring.BUCKET_REJECT)

    def test_unknown_is_kept_by_default(self):
        verdict = self._score(STATUS_UNKNOWN)
        self.assertEqual(verdict.bucket, scoring.BUCKET_VERIFY)
        self.assertEqual(verdict.reason, scoring.REASON_UNKNOWN)

    def test_unknown_can_be_dropped_explicitly(self):
        policy = scoring.Policy(drop_unknown=True)
        self.assertEqual(self._score(STATUS_UNKNOWN, policy=policy).bucket,
                         scoring.BUCKET_REJECT)

    def test_syntax_failure_scores_zero(self):
        verdict = scoring.score_address(
            syntax_ok=False,
            syntax_reason=syntax.R_NO_AT,
            classification=self.clean,
            domain_status=STATUS_UNKNOWN,
            policy=self.policy,
        )
        self.assertEqual(verdict.score, 0)
        self.assertEqual(verdict.bucket, scoring.BUCKET_REJECT)
        self.assertTrue(verdict.reason.startswith(scoring.REASON_SYNTAX))

    def test_disposable_rejected_by_default_and_kept_on_request(self):
        disposable = classify.Classification(is_disposable=True)
        self.assertEqual(self._score(STATUS_MX_OK, disposable).bucket,
                         scoring.BUCKET_REJECT)
        keep = scoring.Policy(drop_disposable=False)
        self.assertEqual(self._score(STATUS_MX_OK, disposable, keep).bucket,
                         scoring.BUCKET_VERIFY)

    def test_typo_routes_to_review_even_with_live_mx(self):
        typo = classify.Classification(typo_suggestion="gmail.com")
        verdict = self._score(STATUS_MX_OK, typo)
        self.assertEqual(verdict.bucket, scoring.BUCKET_REVIEW)
        self.assertLessEqual(verdict.score, 25)

    def test_role_kept_and_flagged_not_scored_down(self):
        role = classify.Classification(is_role=True)
        verdict = self._score(STATUS_MX_OK, role)
        self.assertEqual(verdict.bucket, scoring.BUCKET_VERIFY)
        self.assertEqual(verdict.reason, scoring.REASON_ROLE)
        # Deliverability is unaffected by being an alias; only the routing
        # policy cares.
        self.assertEqual(verdict.score, self._score(STATUS_MX_OK).score)
        drop = scoring.Policy(drop_role=True)
        self.assertEqual(self._score(STATUS_MX_OK, role, drop).bucket,
                         scoring.BUCKET_REJECT)

    def test_role_survives_when_dns_is_unavailable(self):
        # Regression: a score penalty for role accounts combined with the
        # lower base score for unknown domains pushed them under the reject
        # threshold, so --skip-dns silently dropped every alias.
        role = classify.Classification(is_role=True)
        self.assertEqual(self._score(STATUS_UNKNOWN, role).bucket, scoring.BUCKET_VERIFY)


class TestDomainCache(unittest.TestCase):
    def test_round_trip_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.sqlite"
            with domaincache.DomainCache(path) as cache:
                cache.put_many([
                    domaincache.DomainRecord("live.com", STATUS_MX_OK, "mx.live.com", "NOERROR"),
                    domaincache.DomainRecord("dead.example", STATUS_NXDOMAIN, "", "NXDOMAIN"),
                ])
                self.assertEqual(len(cache), 2)
                self.assertEqual(cache.get("live.com").mx_hosts, "mx.live.com")
                self.assertEqual(set(cache.fresh_statuses()), {"live.com", "dead.example"})

            # An "unknown" written far enough in the past must not be reused.
            with domaincache.DomainCache(path) as cache:
                cache.put_many([
                    domaincache.DomainRecord(
                        "stale.example", STATUS_UNKNOWN, checked_at=time.time() - 86400 * 5
                    )
                ])
                self.assertNotIn("stale.example", cache.fresh_statuses())
                self.assertIsNone(cache.get("stale.example"))

    def test_upsert_replaces_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            with domaincache.DomainCache(Path(tmp) / "c.sqlite") as cache:
                cache.put_many([domaincache.DomainRecord("x.com", STATUS_UNKNOWN)])
                cache.put_many([domaincache.DomainRecord("x.com", STATUS_MX_OK, "mx.x.com")])
                self.assertEqual(len(cache), 1)
                self.assertEqual(cache.get("x.com").status, STATUS_MX_OK)


class TestCSVHandling(unittest.TestCase):
    def test_email_column_detection(self):
        self.assertEqual(resolve_email_column(["name", "Email", "co"], None), 1)
        self.assertEqual(resolve_email_column(["a", "work email"], None), 1)
        self.assertEqual(resolve_email_column(["a", "contact_mail_addr"], None), 1)
        self.assertEqual(resolve_email_column(["a", "b", "c"], "2"), 2)
        self.assertEqual(resolve_email_column(["a", "Mail"], "mail"), 1)
        with self.assertRaises(ValueError):
            resolve_email_column(["a", "b"], None)
        with self.assertRaises(ValueError):
            resolve_email_column(["a", "b"], "9")

    def test_delimiter_sniffing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "semi.csv"
            path.write_text("name;email\nJane;jane@example.com\n", encoding="utf-8")
            self.assertEqual(sniff_delimiter(path, None), ";")
            self.assertEqual(sniff_delimiter(path, ","), ",")


SAMPLE_CSV = """first_name,email,company
Jane,jane@gmail.com,Acme
Dup,JANE@gmail.com,Acme
Bad,not-an-email,Acme
Typo,bob@gmial.com,Acme
Throwaway,x@mailinator.com,Acme
Role,info@gmail.com,Acme
Missing,,Acme
Wrapped,Sue Smith <sue@yahoo.com>,Acme
"""


class TestPipelineEndToEnd(unittest.TestCase):
    """Runs the whole pipeline with DNS disabled, so it is hermetic."""

    def _run(self, csv_text=SAMPLE_CSV, **overrides):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        source = root / "in.csv"
        source.write_text(csv_text, encoding="utf-8")
        config = RunConfig(
            input_path=source,
            output_dir=root / "out",
            cache_path=root / "cache.sqlite",
            skip_dns=True,
            quiet=True,
            **overrides,
        )
        stats, paths = Pipeline(config).run()
        return stats, paths, root

    @staticmethod
    def _rows(path: Path) -> list[dict]:
        with open(path, encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_funnel_counts(self):
        stats, paths, _ = self._run()
        self.assertEqual(stats.total_rows, 8)
        self.assertEqual(stats.duplicates, 1)          # JANE@ collides with jane@
        self.assertEqual(stats.syntax_invalid, 2)      # "not-an-email" and ""
        self.assertEqual(stats.review, 1)              # gmial.com
        self.assertEqual(stats.buckets["reject"], 4)   # 2 syntax + 1 dup + 1 disposable
        self.assertEqual(stats.kept, 3)                # jane, info@, sue

    def test_outputs_preserve_original_columns_and_add_verdicts(self):
        _, paths, _ = self._run()
        rows = self._rows(paths["verify"])
        self.assertEqual(len(rows), 3)
        first = rows[0]
        self.assertEqual(first["first_name"], "Jane")
        self.assertEqual(first["company"], "Acme")
        self.assertEqual(first["ef_email"], "jane@gmail.com")
        self.assertEqual(first["ef_bucket"], "verify")
        self.assertTrue(first["ef_score"].isdigit())

    def test_wrapped_address_is_normalised_in_output(self):
        _, paths, _ = self._run()
        emails = {r["ef_email"] for r in self._rows(paths["verify"])}
        self.assertIn("sue@yahoo.com", emails)

    def test_review_bucket_carries_the_suggestion(self):
        _, paths, _ = self._run()
        rows = self._rows(paths["review"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ef_suggested_domain"], "gmail.com")
        self.assertEqual(rows[0]["ef_reason"], scoring.REASON_TYPO)

    def test_rejects_are_explained(self):
        _, paths, _ = self._run()
        reasons = {r["ef_email"] or r["email"]: r["ef_reason"]
                   for r in self._rows(paths["reject"])}
        self.assertIn(scoring.REASON_DISPOSABLE, reasons.values())
        self.assertIn(scoring.REASON_DUPLICATE, reasons.values())
        self.assertTrue(any(v.startswith("syntax:") for v in reasons.values()))

    def test_dedupe_can_be_disabled(self):
        stats, _, _ = self._run(dedupe=False)
        self.assertEqual(stats.duplicates, 0)
        self.assertEqual(stats.kept, 4)

    def test_drop_role_policy(self):
        stats, paths, _ = self._run(policy=scoring.Policy(drop_role=True))
        emails = {r["ef_email"] for r in self._rows(paths["verify"])}
        self.assertNotIn("info@gmail.com", emails)

    def test_limit_truncates_input(self):
        stats, _, _ = self._run(limit=3)
        self.assertEqual(stats.total_rows, 3)

    def test_headerless_input(self):
        stats, _, _ = self._run(
            csv_text="jane@gmail.com\nbroken\n",
            has_header=False,
            email_column="0",
        )
        self.assertEqual(stats.total_rows, 2)
        self.assertEqual(stats.syntax_valid, 1)

    def test_ragged_rows_do_not_crash(self):
        stats, paths, _ = self._run(
            csv_text="first_name,email,company\nJane\nBob,bob@acme.com\n"
        )
        self.assertEqual(stats.total_rows, 2)
        self.assertEqual(stats.malformed_rows, 1)
        self.assertEqual(len(self._rows(paths["verify"])), 1)

    def test_sort_by_score_orders_verify_best_first(self):
        _, paths, _ = self._run(sort_by_score=True)
        rows = self._rows(paths["verify"])
        scores = [int(r["ef_score"]) for r in rows]
        self.assertEqual(scores, sorted(scores, reverse=True))
        # The header must survive the shard merge, and no row may be lost.
        self.assertEqual(len(rows), 3)
        self.assertEqual(set(rows[0].keys()) & {"first_name", "ef_email"},
                         {"first_name", "ef_email"})

    def test_sort_leaves_no_temporary_files(self):
        _, paths, root = self._run(sort_by_score=True)
        self.assertFalse((root / "out" / ".sort").exists())

    def test_sorted_and_unsorted_hold_the_same_rows(self):
        _, unsorted_paths, _ = self._run()
        _, sorted_paths, _ = self._run(sort_by_score=True)
        self.assertEqual(
            {r["ef_email"] for r in self._rows(unsorted_paths["verify"])},
            {r["ef_email"] for r in self._rows(sorted_paths["verify"])},
        )

    def test_sort_handles_a_wide_score_spread(self):
        rows = ["email"]
        # Mix of syntax failures, disposables and live-ish domains so the
        # kept set spans several score bands.
        for i in range(200):
            rows.append(f"user{i}@example{i % 7}.com")
        _, paths, _ = self._run(csv_text="\n".join(rows) + "\n", sort_by_score=True)
        scores = [int(r["ef_score"]) for r in self._rows(paths["verify"])]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(len(scores), 200)

    def test_reports_written(self):
        stats, _, root = self._run()
        json_path, md_path = report.write_reports(
            root / "out", stats, scoring.Policy(), 0.0008
        )
        self.assertTrue(json_path.exists() and md_path.exists())
        text = md_path.read_text(encoding="utf-8")
        self.assertIn("# Email prefilter report", text)
        self.assertIn("Cost", text)

    def test_cost_model_arithmetic(self):
        stats, _, _ = self._run()
        model = report.cost_model(stats, 0.001)
        self.assertAlmostEqual(model["cost_without_filter"], 8 * 0.001, places=6)
        self.assertAlmostEqual(model["cost_with_filter"], 3 * 0.001, places=6)
        self.assertAlmostEqual(model["savings"], 5 * 0.001, places=6)


class TestGzipInput(unittest.TestCase):
    def test_gzipped_csv(self):
        import gzip

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "in.csv.gz"
            with gzip.open(source, "wt", encoding="utf-8", newline="") as handle:
                handle.write("email\njane@gmail.com\nbroken\n")
            config = RunConfig(
                input_path=source,
                output_dir=root / "out",
                cache_path=root / "cache.sqlite",
                skip_dns=True,
                quiet=True,
            )
            stats, _ = Pipeline(config).run()
            self.assertEqual(stats.total_rows, 2)
            self.assertEqual(stats.syntax_valid, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
