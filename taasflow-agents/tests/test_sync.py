"""Test plan from the build instructions, plus the invariants worth guarding.

Run with:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import datetime as _dt
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import load_workbook  # noqa: E402

from raid_attio_sync.attio import InMemoryAttio  # noqa: E402
from raid_attio_sync.config import Config  # noqa: E402
from raid_attio_sync.digest import save_decision  # noqa: E402
from raid_attio_sync.engine import SyncEngine  # noqa: E402
from raid_attio_sync.matching import title_overlap, title_similarity  # noqa: E402
from raid_attio_sync.model import Item  # noqa: E402
from raid_attio_sync.parse import compose_content, parse_content  # noqa: E402
from raid_attio_sync.workbook import RaidWorkbook  # noqa: E402
from tools.seed_fixture import seed  # noqa: E402

TODAY = _dt.date(2026, 8, 8)

REAL_TASK = (
    "[A-152 · FLOW COMPANIES] Decide interim social ownership if the hire is not active. "
    "The GTM Executive Dashboard lists this as an executive decision due 3 Aug. "
    "| Owner: Chris / João | Deliverable: named interim owner "
    "| Done when: the social launch gate has an accountable person "
    "| RAID: RSK-020 | ESCALATION: management decision, overdue"
)


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="raid-sync-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def make_cfg(self, workbook: Path, **overrides) -> Config:
        base = {
            "workbook_path": str(workbook),
            "dry_run": False,
            "paths": {"state_dir": str(self.tmp / "state"), "export": str(self.tmp / "in.json")},
            "notify": {"channels": ["file"]},
        }
        base.update(overrides)
        return Config.load(overrides=base)

    def seeded(self):
        book, tasks = seed(self.tmp / "fx")
        cfg = self.make_cfg(book)
        client = InMemoryAttio(json.loads(tasks.read_text())["tasks"])
        return cfg, client, book

    @staticmethod
    def raid_rows(cfg, book) -> dict[str, dict]:
        with RaidWorkbook(book, cfg.data) as wb:
            return {item.ref: item for item in wb.read_workplan()}

    @staticmethod
    def sync_log(cfg, book) -> list[dict]:
        wb = load_workbook(book)
        ws = wb[cfg.data["sheets"]["synclog"]]
        headers = [c.value for c in ws[1]]
        rows = []
        for row in ws.iter_rows(min_row=2, values_only=True):
            if any(v not in (None, "") for v in row):
                rows.append(dict(zip(headers, row)))
        wb.close()
        return rows


class TestParsing(Base):
    def test_parses_a_real_task(self):
        parsed = parse_content(REAL_TASK)
        self.assertEqual(parsed["action_id"], "A-152")
        self.assertEqual(parsed["client"], "FLOW COMPANIES")
        self.assertEqual(parsed["owner"], "Chris / João")
        self.assertEqual(parsed["raid_refs"], ["RSK-020"])
        self.assertTrue(parsed["title"].startswith("Decide interim social ownership"))

    def test_parses_flags_without_eating_the_client(self):
        parsed = parse_content("[A-145 · MARKET MOVERS / COGENT LAW · CRITICAL] Do a thing. | RAID: DEP-027")
        self.assertEqual(parsed["client"], "MARKET MOVERS / COGENT LAW")
        self.assertEqual(parsed["flags"], ["CRITICAL"])
        self.assertEqual(parsed["raid_refs"], ["DEP-027"])

    def test_compose_parse_round_trip(self):
        """A composed task must parse back identically, or the sync writes forever."""
        item = Item(
            source="raid", key="DEP-1", client="HIGHLANDER",
            title="Get the new Facebook review link. It gates Ref 34",
            description="Requested in the group chat. Still outstanding.",
            owner="Fabi", raid_ref="DEP-023",
        )
        parsed = parse_content(compose_content(item))
        self.assertEqual(parsed["client"], "HIGHLANDER")
        self.assertEqual(parsed["owner"], "Fabi")
        self.assertEqual(parsed["raid_refs"], ["DEP-023"])
        # the internal sentence break is neutralised so the title survives
        self.assertEqual(parsed["title"], "Get the new Facebook review link; It gates Ref 34")

    def test_action_id_is_not_mistaken_for_a_raid_ref(self):
        self.assertEqual(parse_content("[A-152 · X] T. | RAID: RSK-020")["raid_refs"], ["RSK-020"])


class TestScoring(Base):
    def test_near_match_trap_is_below_the_link_threshold(self):
        score = title_similarity("UAE campaign list", "UAE list — campaigns")
        self.assertLess(score, 0.82)
        self.assertGreaterEqual(score, 0.5)

    def test_overlap_rescues_reordered_titles_for_the_digest(self):
        # The example from the build instructions: same task, almost no shared ordering.
        self.assertLess(title_similarity("UAE list prep", "Prepare Flow UAE targeting list"), 0.5)
        self.assertGreaterEqual(title_overlap("UAE list prep", "Prepare Flow UAE targeting list"), 0.5)

    def test_unrelated_titles_stay_out_of_the_digest(self):
        a = "Get the new Facebook review link from Robert"
        b = "Determine why Facebook records zero leads on every day of spend"
        self.assertLess(max(title_similarity(a, b), title_overlap(a, b)), 0.5)


class TestClientResolution(Base):
    def setUp(self):
        super().setUp()
        self.cfg = Config.load()

    def test_specific_client_resolves(self):
        entry = self.cfg.resolve_client("MARKET MOVERS / COGENT LAW")
        self.assertEqual(entry["record_id"], "f536dde7-60ca-4e60-9bcf-170a1b6adb2d")

    def test_sub_account_alone_resolves(self):
        self.assertEqual(
            self.cfg.client_record_id("COGENT LAW"), "f536dde7-60ca-4e60-9bcf-170a1b6adb2d"
        )

    def test_agency_name_does_not_inherit_a_sub_accounts_record(self):
        """'MARKET MOVERS' must not resolve to whichever sub-account is listed first."""
        self.assertIsNone(self.cfg.client_record_id("MARKET MOVERS"))
        self.assertEqual(self.cfg.unresolved_clients(["MARKET MOVERS"]), ["MARKET MOVERS"])

    def test_unknown_client_is_reported_not_guessed(self):
        self.assertIsNone(self.cfg.client_record_id("SOME NEW CLIENT"))


class TestSeedPlan(Base):
    """Test plan step 2: all four seeded cases land per the conflict table."""

    def setUp(self):
        super().setUp()
        self.cfg, self.client, self.book = self.seeded()
        self.result = SyncEngine(self.cfg, self.client).run()

    def test_no_errors(self):
        self.assertEqual(self.result.errors, [])

    def test_raid_row_without_a_task_is_created_in_attio(self):
        created = {c["raid_ref"] for c in self.result.created}
        self.assertIn("RSK-101", created)
        contents = [t["content"] for t in self.client.tasks.values()]
        self.assertTrue(any("RAID: RSK-101" in c for c in contents))

    def test_created_task_is_linked_to_the_right_client_record(self):
        created = next(c for c in self.result.created if c["raid_ref"] == "RSK-101")
        self.assertEqual(created["linked_record_id"], "dfb11709-d4b7-47f7-890c-01cf3c4df49b")

    def test_attio_task_without_a_raid_row_is_imported(self):
        imported = {i["attio_id"] for i in self.result.imported}
        self.assertIn("tsk-seed-orphan", imported)
        rows = self.raid_rows(self.cfg, self.book)
        new = next(r for r in rows.values() if r.attio_id == "tsk-seed-orphan")
        self.assertEqual(new.added_by, "sync")
        self.assertTrue(new.ref.startswith("SYNC-"))

    def test_status_change_in_attio_wins(self):
        fields = [(c.item_ref, c.field, c.direction) for c in self.result.updated]
        self.assertIn(("DEP-102", "Status", "attio→raid"), fields)
        self.assertTrue(self.raid_rows(self.cfg, self.book)["DEP-102"].done)

    def test_due_change_in_raid_wins(self):
        fields = [(c.item_ref, c.field, c.direction) for c in self.result.updated]
        self.assertIn(("ISS-103", "Due", "raid→attio"), fields)
        self.assertEqual(
            self.client.tasks["tsk-seed-due"]["deadline_at"],
            f"{(TODAY + _dt.timedelta(days=9)).isoformat()}T00:00:00.000Z",
        )

    def test_every_change_is_logged(self):
        log = self.sync_log(self.cfg, self.book)
        logged = {(r["ItemRef"], r["Field"]) for r in log}
        self.assertIn(("DEP-102", "Status"), logged)
        self.assertIn(("ISS-103", "Due"), logged)
        self.assertIn(("RSK-101", "created"), logged)
        self.assertEqual(len(log), self.result.write_count)
        self.assertTrue(all(r["RunId"] == self.result.run_id for r in log))

    def test_near_match_trap_digests_instead_of_linking(self):
        """Test plan step 3: must go to digest, not auto-link."""
        pairs = {(m.raid.ref, m.attio.key) for m in self.result.maybes}
        self.assertIn(("ASM-104", "tsk-seed-trap"), pairs)
        self.assertNotIn("ASM-104", {c["raid_ref"] for c in self.result.created})
        self.assertNotIn("tsk-seed-trap", {i["attio_id"] for i in self.result.imported})
        self.assertIsNone(self.raid_rows(self.cfg, self.book)["ASM-104"].attio_id)

    def test_digest_is_written_with_a_confirmable_id(self):
        pending = json.loads((self.cfg.state_dir / "pending-pairs.json").read_text())
        self.assertEqual([p["id"] for p in pending], ["ASM-104~tsk-seed-trap"])
        self.assertIn("UAE", (self.cfg.state_dir / "digest-latest.md").read_text())


class TestIdempotence(Base):
    """Test plan step 4: a second run in a row must be a no-op."""

    def test_second_run_writes_nothing(self):
        cfg, client, book = self.seeded()
        first = SyncEngine(cfg, client).run()
        self.assertGreater(first.write_count, 0)

        before = len(client.write_calls)
        second = SyncEngine(cfg, client).run()

        self.assertEqual(second.write_count, 0, msg=second.summary())
        self.assertEqual(second.updated, [])
        self.assertEqual(second.created, [])
        self.assertEqual(second.imported, [])
        self.assertEqual(second.linked, [])
        self.assertEqual(len(client.write_calls), before, "second run touched Attio")
        self.assertEqual(len(self.sync_log(cfg, book)), first.write_count)

    def test_third_run_also_writes_nothing(self):
        cfg, client, book = self.seeded()
        SyncEngine(cfg, client).run()
        SyncEngine(cfg, client).run()
        self.assertEqual(SyncEngine(cfg, client).run().write_count, 0)


class TestSafety(Base):
    def test_locked_workbook_blocks_writes_in_both_directions(self):
        cfg, client, book = self.seeded()
        lock = book.with_name(f"~${book.name}")
        lock.write_text("")

        result = SyncEngine(cfg, client).run()

        self.assertTrue(result.errors)
        self.assertEqual(result.write_count, 0)
        self.assertEqual(client.write_calls, [], "wrote to Attio while unable to log it")

    def test_deletes_never_propagate(self):
        """A RAID row pointing at a vanished task is flagged, never cleared or recreated.

        Uses ISS-103, which stays open: a closed row would be skipped by the
        create step anyway and the test would pass without proving anything.
        """
        cfg, client, book = self.seeded()
        SyncEngine(cfg, client).run()
        self.assertFalse(self.raid_rows(cfg, book)["ISS-103"].done, "row must be open")
        del client.tasks["tsk-seed-due"]
        creates_before = len([c for c in client.calls if c[0] == "create_task"])

        result = SyncEngine(cfg, client).run()

        reasons = [f.get("reason", "") for f in result.flags]
        self.assertTrue(any("does not resolve" in r for r in reasons), result.flags)
        row = self.raid_rows(cfg, book)["ISS-103"]
        self.assertEqual(row.attio_id, "tsk-seed-due", "link was cleared")
        self.assertNotIn("ISS-103", {c["raid_ref"] for c in result.created},
                         "created a replacement for a deleted task")
        self.assertEqual(
            len([c for c in client.calls if c[0] == "create_task"]), creates_before,
            "the run made a task after a delete",
        )

    def test_a_row_orphaned_by_a_delete_stays_quiet_on_later_runs(self):
        cfg, client, book = self.seeded()
        SyncEngine(cfg, client).run()
        del client.tasks["tsk-seed-due"]
        SyncEngine(cfg, client).run()

        third = SyncEngine(cfg, client).run()
        self.assertEqual(third.created, [])
        self.assertEqual(third.write_count, 0)

    def test_ambiguous_raid_ref_is_not_auto_linked(self):
        """Live data has two tasks quoting RSK-019 — a shared ref is not a pairing."""
        cfg, client, book = self.seeded()
        for suffix in ("a", "b"):
            client.tasks[f"dupe-{suffix}"] = {
                "task_id": f"dupe-{suffix}",
                "content": f"[A-90{suffix} · HIGHLANDER] Chase item {suffix}. | RAID: RSK-101",
                "deadline_at": None,
                "is_completed": False,
                "linked_records": [],
                "assignees": [],
            }
        result = SyncEngine(cfg, client).run()

        self.assertTrue(any(f.get("ref") == "RSK-101" for f in result.flags), result.flags)
        linked = {l["raid_ref"]: l["tier"] for l in result.linked}
        self.assertNotEqual(linked.get("RSK-101"), "raid_ref")

    def test_parked_write_survives_a_crash_without_duplicating(self):
        """Kill the run between the Attio create and the workbook save."""
        cfg, client, book = self.seeded()

        boom = RuntimeError("workbook exploded")
        engine = SyncEngine(cfg, client)
        original = engine._import_into_raid

        def explode(*args, **kwargs):
            raise boom

        engine._import_into_raid = explode
        with self.assertRaises(RuntimeError):
            engine.run()

        created_first = [c for c in client.calls if c[0] == "create_task"]
        self.assertEqual(len(created_first), 1)

        # Next run: must recover the link, not create a second task.
        recovered = SyncEngine(cfg, client).run()
        self.assertEqual(
            len([c for c in client.calls if c[0] == "create_task"]), 1,
            "created a duplicate task after a crash",
        )
        self.assertIsNotNone(self.raid_rows(cfg, book)["RSK-101"].attio_id)
        self.assertEqual(recovered.errors, [])

    def test_dry_run_touches_nothing(self):
        cfg, client, book = self.seeded()
        cfg.data["dry_run"] = True
        before = book.read_bytes()

        result = SyncEngine(cfg, client).run()

        self.assertTrue(result.dry_run)
        self.assertGreater(len(result.created) + len(result.updated), 0)
        self.assertEqual(client.write_calls, [])
        self.assertEqual(book.read_bytes(), before, "dry run modified the workbook")


class TestConflictTable(Base):
    def test_owner_comes_from_attio_only_when_raid_is_blank(self):
        cfg, client, book = self.seeded()
        wb = load_workbook(book)
        ws = wb[cfg.data["sheets"]["workplan"]]
        headers = {c.value: i for i, c in enumerate(ws[1], 1)}
        for row in range(2, ws.max_row + 1):
            if ws.cell(row=row, column=headers["Ref"]).value == "ISS-103":
                ws.cell(row=row, column=headers["Owner"]).value = None
        wb.save(book)
        wb.close()

        result = SyncEngine(cfg, client).run()

        owner_changes = {(c.item_ref, c.direction): c.new for c in result.updated if c.field == "Owner"}
        self.assertEqual(owner_changes.get(("ISS-103", "attio→raid")), "Fabi")
        self.assertEqual(self.raid_rows(cfg, book)["ISS-103"].owner, "Fabi")

    def test_raid_owner_wins_but_is_blocked_by_the_api(self):
        cfg, client, book = self.seeded()
        wb = load_workbook(book)
        ws = wb[cfg.data["sheets"]["workplan"]]
        headers = {c.value: i for i, c in enumerate(ws[1], 1)}
        for row in range(2, ws.max_row + 1):
            if ws.cell(row=row, column=headers["Ref"]).value == "ISS-103":
                ws.cell(row=row, column=headers["Owner"], value="Marcos")
        wb.save(book)
        wb.close()

        result = SyncEngine(cfg, client).run()

        blocked = {(c.item_ref, c.field): c.blocked for c in result.blocked}
        self.assertIn(("ISS-103", "Owner"), blocked)
        self.assertIn("content", blocked[("ISS-103", "Owner")])
        self.assertIn("Owner", (cfg.state_dir / "digest-latest.md").read_text())

    def test_content_updates_are_attempted_when_config_allows(self):
        cfg, client, book = self.seeded()
        cfg.data["attio"]["updatable_fields"].append("content")
        result = SyncEngine(cfg, client).run()
        self.assertEqual([c for c in result.blocked if c.api_field == "content"], [])


class TestDecisions(Base):
    def test_yes_links_the_pair_on_the_next_run(self):
        cfg, client, book = self.seeded()
        SyncEngine(cfg, client).run()
        save_decision(cfg, "ASM-104~tsk-seed-trap", "yes")

        result = SyncEngine(cfg, client).run()

        self.assertIn("ASM-104", {l["raid_ref"] for l in result.linked})
        self.assertEqual(self.raid_rows(cfg, book)["ASM-104"].attio_id, "tsk-seed-trap")
        self.assertEqual(result.maybes, [])

    def test_no_splits_them_and_stops_asking(self):
        cfg, client, book = self.seeded()
        SyncEngine(cfg, client).run()
        save_decision(cfg, "ASM-104~tsk-seed-trap", "no")

        result = SyncEngine(cfg, client).run()

        self.assertEqual(result.maybes, [], "kept asking after an answer")
        self.assertIn("ASM-104", {c["raid_ref"] for c in result.created})
        self.assertIn("tsk-seed-trap", {i["attio_id"] for i in result.imported})

        # ...and it settles: the run after that is a no-op again.
        self.assertEqual(SyncEngine(cfg, client).run().write_count, 0)


class TestSchema(Base):
    def test_missing_columns_and_sync_tab_are_created(self):
        cfg, client, book = self.seeded()
        wb = load_workbook(book)
        del wb[cfg.data["sheets"]["synclog"]]
        ws = wb[cfg.data["sheets"]["workplan"]]
        ws.delete_cols(8)  # drop the AttioID column entirely
        wb.save(book)
        wb.close()

        result = SyncEngine(cfg, client).run()

        self.assertEqual(result.errors, [])
        wb = load_workbook(book)
        self.assertIn(cfg.data["sheets"]["synclog"], wb.sheetnames)
        headers = [c.value for c in wb[cfg.data["sheets"]["workplan"]][1]]
        self.assertIn("AttioID", headers)
        wb.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
