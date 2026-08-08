#!/usr/bin/env python3
"""Build the test-plan fixtures: a RAID workbook and a set of Attio tasks.

Seeds exactly what the build instructions call for:

  1. a RAID row with no Attio task            -> must be created in Attio
  2. an Attio task with no RAID row           -> must be imported into the RAID
  3. a matched pair, status changed in Attio  -> Attio wins, RAID updated
  4. a matched pair, due changed in RAID      -> RAID wins, Attio updated
  5. a near-match trap                        -> must digest, never auto-link

Usage:  python3 tools/seed_fixture.py [outdir]
"""

from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import load_workbook  # noqa: E402

from raid_attio_sync.config import Config  # noqa: E402
from raid_attio_sync.workbook import create_workbook  # noqa: E402

TODAY = _dt.date(2026, 8, 8)


def seed(outdir: Path) -> tuple[Path, Path]:
    outdir.mkdir(parents=True, exist_ok=True)
    cfg = Config.load()
    workbook_path = outdir / "FGV_Command_Center_CRM_RAID.test.xlsx"
    create_workbook(workbook_path, cfg.data)

    wb = load_workbook(workbook_path)
    wp = wb[cfg.data["sheets"]["workplan"]]

    rows = [
        # ref, client, title, description, owner, due, status, attio_id, added_by
        ("RSK-101", "HIGHLANDER", "Get the new Facebook review link from Robert",
         "Requested in the group chat, 46 hours outstanding.", "Fabi",
         TODAY + _dt.timedelta(days=3), "Open", None, ""),

        ("DEP-102", "MARKET MOVERS / COGENT LAW", "Settle one event title for the 12 Aug webinar",
         "Three titles are in play across the landing page, Zoom and the emails.", "John / Fabi",
         TODAY + _dt.timedelta(days=1), "Open", "tsk-seed-status", ""),

        ("ISS-103", "ESL / EQUIPPING ELLS", "Populate the outcome columns in SDR_Weekly_Report",
         "Meetings booked, held and AE-accepted are blank for every week.", "Fabi",
         TODAY + _dt.timedelta(days=9), "Open", "tsk-seed-due", ""),

        ("ASM-104", "MARKET MOVERS", "UAE campaign list",
         "Prepare the targeting list for the UAE push.", "Gui",
         TODAY + _dt.timedelta(days=4), "Open", None, ""),
    ]

    cols = cfg.data["columns"]["workplan"]
    order = ["ref", "client", "title", "description", "owner", "due", "status", "attio_id", "added_by"]
    header = {c.value: i for i, c in enumerate(wp[1], start=1)}
    for r, values in enumerate(rows, start=2):
        for logical, value in zip(order, values):
            wp.cell(row=r, column=header[cols[logical]], value=value)

    crm = wb[cfg.data["sheets"]["crm"]]
    crm_cols = cfg.data["columns"]["crm"]
    crm_header = {c.value: i for i, c in enumerate(crm[1], start=1)}
    for r, (client, record) in enumerate(
        [
            ("HIGHLANDER", "dfb11709-d4b7-47f7-890c-01cf3c4df49b"),
            ("MARKET MOVERS / COGENT LAW", "f536dde7-60ca-4e60-9bcf-170a1b6adb2d"),
            ("ESL / EQUIPPING ELLS", "9e3fd4ae-2fd0-4414-9036-bdc35e548f73"),
        ],
        start=2,
    ):
        crm.cell(row=r, column=crm_header[crm_cols["client"]], value=client)
        crm.cell(row=r, column=crm_header[crm_cols["attio_record_id"]], value=record)

    wb.save(workbook_path)
    wb.close()

    tasks = [
        # 3. matched pair whose status changed in Attio -> Attio wins
        {
            "task_id": "tsk-seed-status",
            "content": "[A-126 · MARKET MOVERS / COGENT LAW] Settle one event title for the 12 Aug "
                       "webinar. Three titles are in play. | Owner: John / Fabi | RAID: DEP-102",
            "deadline_at": (TODAY + _dt.timedelta(days=1)).isoformat(),
            "is_completed": True,
        },
        # 4. matched pair whose due changed in RAID -> RAID wins
        {
            "task_id": "tsk-seed-due",
            "content": "[A-138 · ESL / EQUIPPING ELLS] Populate the outcome columns in "
                       "SDR_Weekly_Report. All three are blank. | Owner: Fabi | RAID: ISS-103",
            "deadline_at": (TODAY + _dt.timedelta(days=2)).isoformat(),
            "is_completed": False,
        },
        # 2. an Attio task with no RAID row -> imported
        {
            "task_id": "tsk-seed-orphan",
            "content": "[A-120 · HIGHLANDER] Determine why Facebook records zero leads on every "
                       "day of spend. ~$347 with no recorded lead. | Owner: Andrew | RAID: ISS-115",
            "deadline_at": (TODAY + _dt.timedelta(days=2)).isoformat(),
            "is_completed": False,
        },
        # 5. the near-match trap -> must go to the digest, not auto-link
        {
            "task_id": "tsk-seed-trap",
            "content": "[A-160 · MARKET MOVERS] UAE list — campaigns. Targeting list work for the "
                       "UAE push. | Owner: Gui",
            "deadline_at": (TODAY + _dt.timedelta(days=4)).isoformat(),
            "is_completed": False,
        },
    ]

    tasks_path = outdir / "mock-tasks.json"
    tasks_path.write_text(json.dumps({"tasks": tasks}, indent=2))
    return workbook_path, tasks_path


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("fixtures")
    book, tasks = seed(target)
    print(f"workbook : {book}")
    print(f"tasks    : {tasks}")
    print()
    print("Try it:")
    print(f"  python3 -m raid_attio_sync --workbook {book} --mock --mock-tasks {tasks} sync")
