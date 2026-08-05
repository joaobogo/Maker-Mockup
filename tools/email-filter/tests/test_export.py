"""Final-export tests: both stages collapsed into one answer per address."""

from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from emailfilter.export import (
    FINAL_DELIVERABLE,
    FINAL_REJECTED,
    FINAL_REVIEW,
    FINAL_UNDELIVERABLE,
    FINAL_UNDETERMINED,
    FINAL_UNVERIFIED,
    _final_for,
    export,
    render,
)
from emailfilter.pipeline import Pipeline, RunConfig
from emailfilter.verifycache import ProbeRecord, VerifyCache

SAMPLE = (
    "first_name,email\n"
    "Jane,jane@gmail.com\n"
    "Dup,JANE@gmail.com\n"
    "Bad,not-an-email\n"
    "Typo,bob@gmial.com\n"
    "Trash,x@mailinator.com\n"
    "Sue,sue@yahoo.com\n"
)


class TestVerdictMapping(unittest.TestCase):
    def test_filter_rejections_stay_rejected(self):
        final, _ = _final_for("reject", None)
        self.assertEqual(final, FINAL_REJECTED)
        # Even if SMTP somehow has an opinion, the filter dropped it first.
        self.assertEqual(_final_for("reject", "deliverable")[0], FINAL_REJECTED)

    def test_review_is_its_own_outcome(self):
        self.assertEqual(_final_for("review", None)[0], FINAL_REVIEW)

    def test_kept_without_smtp_is_unverified_not_good(self):
        final, reason = _final_for("verify", None)
        self.assertEqual(final, FINAL_UNVERIFIED)
        self.assertIn("has not run", reason)

    def test_smtp_verdicts_pass_through(self):
        self.assertEqual(_final_for("verify", "deliverable")[0], FINAL_DELIVERABLE)
        self.assertEqual(_final_for("verify", "undeliverable")[0], FINAL_UNDELIVERABLE)

    def test_inconclusive_smtp_never_reads_as_a_verdict(self):
        # The whole point: none of these may be mistaken for a real answer.
        for status in ("accept_all", "blocked", "temporary", "unknown", "skipped"):
            with self.subTest(status=status):
                final, reason = _final_for("verify", status)
                self.assertEqual(final, FINAL_UNDETERMINED)
                self.assertIn(status, reason)

    def test_unrecognised_smtp_status_is_undetermined(self):
        self.assertEqual(_final_for("verify", "something_new")[0], FINAL_UNDETERMINED)


class TestExport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "leads.csv"
        self.source.write_text(SAMPLE, encoding="utf-8")

        config = RunConfig(
            input_path=self.source,
            output_dir=self.root / "out",
            cache_path=self.root / "cache.sqlite",
            skip_dns=True,
            quiet=True,
        )
        self.stats, _ = Pipeline(config).run()
        self.filter_dir = self.root / "out"

    def _rows(self, path):
        with open(path, encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_every_input_row_appears_exactly_once(self):
        stats, paths = export(self.filter_dir, self.root / "final.csv")
        rows = self._rows(paths["final"])
        self.assertEqual(stats.rows, 6)
        self.assertEqual(len(rows), 6)
        self.assertEqual(sum(stats.finals.values()), 6)
        # Original columns survive the merge.
        self.assertIn("first_name", rows[0])
        self.assertIn("ef_final", rows[0])

    def test_without_smtp_kept_rows_are_unverified(self):
        stats, _ = export(self.filter_dir, self.root / "final.csv")
        self.assertEqual(stats.finals[FINAL_UNVERIFIED], 2)
        self.assertEqual(stats.finals[FINAL_REVIEW], 1)
        self.assertEqual(stats.finals[FINAL_REJECTED], 3)
        self.assertEqual(stats.actionable, 0)

    def test_smtp_results_are_joined_in(self):
        cache_path = self.root / "verify.sqlite"
        with VerifyCache(cache_path) as cache:
            cache.enqueue([
                ("jane@gmail.com", "gmail.com"),
                ("sue@yahoo.com", "yahoo.com"),
                ("info@gmail.com", "gmail.com"),
            ])
            cache.record_many([
                ProbeRecord("jane@gmail.com", "gmail.com", "deliverable", 250, "ok"),
                ProbeRecord("sue@yahoo.com", "yahoo.com", "undeliverable", 550, "no user"),
            ])

        stats, paths = export(
            self.filter_dir, self.root / "final.csv", verify_cache_path=cache_path
        )
        finals = {r["first_name"]: r["ef_final"] for r in self._rows(paths["final"])}
        self.assertEqual(finals["Jane"], FINAL_DELIVERABLE)
        self.assertEqual(finals["Sue"], FINAL_UNDELIVERABLE)
        self.assertEqual(stats.actionable, 2)

    def test_catch_all_does_not_become_deliverable(self):
        cache_path = self.root / "verify.sqlite"
        with VerifyCache(cache_path) as cache:
            cache.enqueue([("jane@gmail.com", "gmail.com")])
            cache.record_many([
                ProbeRecord("jane@gmail.com", "gmail.com", "accept_all", 250, "catch-all")
            ])
        stats, paths = export(
            self.filter_dir, self.root / "final.csv", verify_cache_path=cache_path
        )
        finals = {r["first_name"]: r["ef_final"] for r in self._rows(paths["final"])}
        self.assertEqual(finals["Jane"], FINAL_UNDETERMINED)
        # The duplicate row stays rejected; it never reached SMTP.
        self.assertEqual(finals["Dup"], FINAL_REJECTED)
        self.assertEqual(stats.finals[FINAL_DELIVERABLE], 0)

    def test_mailable_contains_only_confirmed_addresses(self):
        cache_path = self.root / "verify.sqlite"
        with VerifyCache(cache_path) as cache:
            cache.enqueue([("jane@gmail.com", "gmail.com"), ("sue@yahoo.com", "yahoo.com")])
            cache.record_many([
                ProbeRecord("jane@gmail.com", "gmail.com", "deliverable", 250, "ok"),
                ProbeRecord("sue@yahoo.com", "yahoo.com", "accept_all", 250, "catch-all"),
            ])
        stats, paths = export(
            self.filter_dir, self.root / "final.csv", verify_cache_path=cache_path
        )
        mailable = self._rows(paths["mailable"])
        self.assertEqual([r["ef_email"] for r in mailable], ["jane@gmail.com"])
        self.assertEqual(stats.mailable, 1)

    def test_suppression_covers_undeliverable_and_rejected(self):
        cache_path = self.root / "verify.sqlite"
        with VerifyCache(cache_path) as cache:
            cache.enqueue([("sue@yahoo.com", "yahoo.com")])
            cache.record_many([
                ProbeRecord("sue@yahoo.com", "yahoo.com", "undeliverable", 550, "no user")
            ])
        stats, paths = export(
            self.filter_dir, self.root / "final.csv", verify_cache_path=cache_path
        )
        finals = {r["ef_final"] for r in self._rows(paths["suppress"])}
        self.assertEqual(finals, {FINAL_UNDELIVERABLE, FINAL_REJECTED})
        self.assertEqual(stats.suppressed, 4)  # 3 rejected + 1 undeliverable

    def test_derived_files_can_be_skipped(self):
        _, paths = export(
            self.filter_dir, self.root / "final.csv",
            write_mailable=False, write_suppression=False,
        )
        self.assertEqual(set(paths), {"final"})
        self.assertFalse((self.root / "final-mailable.csv").exists())

    def test_missing_cache_is_not_an_error(self):
        stats, _ = export(
            self.filter_dir, self.root / "final.csv",
            verify_cache_path=self.root / "does-not-exist.sqlite",
        )
        self.assertEqual(stats.rows, 6)
        self.assertEqual(stats.finals[FINAL_UNVERIFIED], 2)

    def test_empty_directory_is_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            export(self.root / "nothing", self.root / "final.csv")
        self.assertIn("no filter output", str(ctx.exception))

    def test_non_filter_csv_is_rejected(self):
        bogus = self.root / "bogus"
        bogus.mkdir()
        (bogus / "verify.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            export(bogus, self.root / "final.csv")
        self.assertIn("not filter output", str(ctx.exception))

    def test_render_summarises(self):
        stats, paths = export(self.filter_dir, self.root / "final.csv")
        out = render(stats, paths)
        self.assertIn("Final export", out)
        self.assertIn("definite answer", out)
        self.assertIn("mailable", out)


class TestExportCLI(unittest.TestCase):
    def test_end_to_end_through_the_cli(self):
        from emailfilter import cli

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        source = root / "leads.csv"
        source.write_text(SAMPLE, encoding="utf-8")

        self.assertEqual(cli.main([
            "filter", str(source), "-o", str(root / "out"),
            "--cache", str(root / "c.sqlite"), "--skip-dns", "-q",
        ]), 0)
        self.assertEqual(cli.main([
            "export", str(root / "out"), "-o", str(root / "final.csv"),
            "--verify-cache", str(root / "missing.sqlite"),
        ]), 0)

        self.assertTrue((root / "final.csv").exists())
        self.assertTrue((root / "final-mailable.csv").exists())
        self.assertTrue((root / "final-suppress.csv").exists())

    def test_missing_directory_exits_nonzero(self):
        from emailfilter import cli

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.assertEqual(
            cli.main(["export", str(Path(tmp.name) / "nope"), "-o",
                      str(Path(tmp.name) / "f.csv")]),
            2,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
