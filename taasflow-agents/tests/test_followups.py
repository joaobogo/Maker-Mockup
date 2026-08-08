#!/usr/bin/env python3
"""Offline tests for the follow-up engine. Stdlib unittest — no pytest needed.

Run: python3 tests/test_followups.py
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import sys
import tempfile
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

import followups  # noqa: E402
from crm_source import CsvSource, load_config, parse_date  # noqa: E402

FIXTURE = os.path.join(BASE_DIR, "tests", "fixtures", "crm.test.csv")
MONDAY = dt.date(2026, 8, 10)


def load_test_config():
    config = load_config(os.path.join(BASE_DIR, "config"))
    config["crm"]["source"]["mode"] = "csv"
    return config


class BusinessDayMath(unittest.TestCase):
    def test_add_skips_the_weekend(self):
        # Friday + 1 business day is Monday, not Saturday.
        self.assertEqual(followups.add_business_days(dt.date(2026, 8, 7), 1), dt.date(2026, 8, 10))

    def test_add_multiple(self):
        self.assertEqual(followups.add_business_days(dt.date(2026, 8, 10), 3), dt.date(2026, 8, 13))

    def test_add_zero_is_identity(self):
        self.assertEqual(followups.add_business_days(MONDAY, 0), MONDAY)

    def test_between_ignores_the_weekend(self):
        # Fri -> Mon is one business day, even though three calendar days pass.
        self.assertEqual(
            followups.business_days_between(dt.date(2026, 8, 7), dt.date(2026, 8, 10)), 1
        )

    def test_between_is_zero_when_not_in_the_past(self):
        self.assertEqual(followups.business_days_between(MONDAY, MONDAY), 0)
        self.assertEqual(
            followups.business_days_between(MONDAY, dt.date(2026, 8, 3)), 0
        )


class DateParsing(unittest.TestCase):
    def test_iso(self):
        self.assertEqual(parse_date("2026-08-10"), MONDAY)

    def test_day_first(self):
        self.assertEqual(parse_date("10/08/2026"), MONDAY)

    def test_blank_and_none(self):
        self.assertIsNone(parse_date(""))
        self.assertIsNone(parse_date(None))
        self.assertIsNone(parse_date("not a date"))

    def test_excel_serial_roundtrip(self):
        # Whatever the serial, it must survive a round trip through the parser.
        serial_for_monday = (MONDAY - dt.date(1900, 1, 1)).days + 2
        self.assertEqual(parse_date(serial_for_monday), MONDAY)

    def test_datetime_input(self):
        self.assertEqual(parse_date(dt.datetime(2026, 8, 10, 14, 30)), MONDAY)


class Evaluation(unittest.TestCase):
    def setUp(self):
        self.config = load_test_config()
        self.rows = CsvSource(FIXTURE).read_rows()

    def evaluate(self, state=None):
        return followups.evaluate(self.rows, self.config, MONDAY, state or [])

    def test_only_the_genuinely_due_contacts_come_back(self):
        result = self.evaluate()
        due_emails = {item["email"] for item in result["due"]}
        # 'replied@' is due here on purpose: only the thread check can rule it out,
        # and that is the agent's job, not this file's.
        self.assertEqual(due_emails, {"due@example.com", "replied@example.com"})

    def test_terminal_and_not_yet_due_are_silent(self):
        result = self.evaluate()
        reported = {i["email"] for i in result["due"]} | {i["email"] for i in result["skipped"]}
        self.assertNotIn("closed@example.com", reported)
        self.assertNotIn("future@example.com", reported)

    def test_recent_touch_is_skipped_with_a_reason(self):
        result = self.evaluate()
        skip = next(i for i in result["skipped"] if i["email"] == "touched@example.com")
        self.assertIn("business day", skip["reason"])

    def test_notes_hold_wins_over_a_due_date(self):
        result = self.evaluate()
        skip = next(i for i in result["skipped"] if i["email"] == "held@example.com")
        self.assertIn("2026-09-01", skip["reason"])

    def test_missing_email_is_skipped_not_crashed(self):
        result = self.evaluate()
        reasons = [i["reason"] for i in result["skipped"] if i["contact"] == "No Email"]
        self.assertEqual(reasons, [followups.SKIP_NO_EMAIL])

    def test_already_drafted_today_is_not_drafted_twice(self):
        state = [{"date": "2026-08-10", "email": "due@example.com", "action": "drafted"}]
        result = self.evaluate(state)
        self.assertNotIn("due@example.com", {i["email"] for i in result["due"]})
        skip = next(i for i in result["skipped"] if i["email"] == "due@example.com")
        self.assertEqual(skip["reason"], followups.SKIP_ALREADY_DRAFTED)

    def test_stage_drives_the_next_touch_date(self):
        result = self.evaluate()
        due = next(i for i in result["due"] if i["email"] == "due@example.com")
        # proposal = 2 business days -> Wed 12 Aug
        self.assertEqual(due["cadence_business_days"], 2)
        self.assertEqual(due["next_touch_if_drafted"], "2026-08-12")

    def test_lead_stage_uses_its_own_cadence(self):
        result = self.evaluate()
        due = next(i for i in result["due"] if i["email"] == "replied@example.com")
        self.assertEqual(due["cadence_business_days"], 3)


class NotesDirectives(unittest.TestCase):
    def setUp(self):
        self.stages = load_test_config()["stages"]

    def test_cadence_override(self):
        self.assertEqual(followups.cadence_for("proposal", "cadence:7d please", self.stages), 7)

    def test_stage_default_when_no_override(self):
        self.assertEqual(followups.cadence_for("proposal", "nothing here", self.stages), 2)

    def test_unknown_stage_falls_back_to_the_default(self):
        self.assertEqual(followups.cadence_for("mystery", "", self.stages), 3)

    def test_hold_directive_parses(self):
        self.assertEqual(
            followups.notes_hold_until("hold:2026-09-01 board meeting"), dt.date(2026, 9, 1)
        )
        self.assertIsNone(followups.notes_hold_until("no directive"))


class DraftLinting(unittest.TestCase):
    def setUp(self):
        self.stages = load_test_config()["stages"]

    def test_a_good_draft_passes(self):
        text = (
            "You mentioned the UAE list was sitting with legal. "
            "Has that cleared, or should I send a version that leaves those sites out?"
        )
        self.assertTrue(followups.lint_draft(text, self.stages)["ok"])

    def test_banned_phrases_are_caught(self):
        result = followups.lint_draft("Just circling back on this — any news?", self.stages)
        self.assertFalse(result["ok"])
        self.assertTrue(any("circling back" in p for p in result["problems"]))

    def test_too_long_is_caught(self):
        text = "One thing. Two things. Three things. Four things? "
        result = followups.lint_draft(text, self.stages)
        self.assertFalse(result["ok"])
        self.assertTrue(any("max 3" in p for p in result["problems"]))

    def test_a_draft_with_no_ask_is_caught(self):
        result = followups.lint_draft("The revised SOW is attached.", self.stages)
        self.assertFalse(result["ok"])
        self.assertTrue(any("concrete ask" in p for p in result["problems"]))

    def test_empty_is_caught(self):
        self.assertFalse(followups.lint_draft("", self.stages)["ok"])

    def test_abbreviations_do_not_inflate_the_count(self):
        text = "We can start with two sites, e.g. Lisbon and Porto, then widen. Worth a call?"
        self.assertEqual(followups.count_sentences(text), 2)


class WriteBack(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "crm.csv")
        shutil.copy(FIXTURE, self.path)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_update_writes_only_the_named_row(self):
        source = CsvSource(self.path)
        source.update_row(0, {"LastTouch": "2026-08-10", "NextTouch": "2026-08-12"})
        rows = source.read_rows()
        self.assertEqual(rows[0]["LastTouch"], "2026-08-10")
        self.assertEqual(rows[0]["NextTouch"], "2026-08-12")
        # Neighbours untouched.
        self.assertEqual(rows[1]["LastTouch"], "2026-08-04")
        self.assertEqual(rows[2]["NextTouch"], "2026-08-10")

    def test_unknown_column_is_refused(self):
        with self.assertRaises(KeyError):
            CsvSource(self.path).update_row(0, {"NotAColumn": "x"})

    def test_row_beyond_the_end_is_refused(self):
        with self.assertRaises(IndexError):
            CsvSource(self.path).update_row(999, {"LastTouch": "2026-08-10"})

    def test_unquoted_comma_in_notes_survives_a_write(self):
        # A human typing a comma into Notes without quoting it used to make the
        # next write-back throw. The tail must be healed back onto Notes.
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(
                "Comma Person,Testco Eight,comma@example.com,lead,2026-08-10,"
                "2026-08-01,Fabiana,slower cadence, quarter-end crunch\n"
            )
        source = CsvSource(self.path)
        rows = source.read_rows()
        self.assertEqual(rows[-1]["Notes"], "slower cadence, quarter-end crunch")

        source.update_row(len(rows) - 1, {"LastTouch": "2026-08-10"})
        healed = CsvSource(self.path).read_rows()
        self.assertEqual(healed[-1]["Notes"], "slower cadence, quarter-end crunch")
        self.assertEqual(healed[-1]["LastTouch"], "2026-08-10")
        self.assertEqual(healed[-1]["Email"], "comma@example.com")

    def test_a_failed_write_leaves_the_file_intact(self):
        with open(self.path, encoding="utf-8") as handle:
            before = handle.read()
        with self.assertRaises(KeyError):
            CsvSource(self.path).update_row(0, {"Nope": "x"})
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
