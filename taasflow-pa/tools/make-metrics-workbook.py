#!/usr/bin/env python3
"""
Builds Metrics.xlsx — the workbook Bots 19, 20 and 21 write into and Bot 12 reads.

Three named Excel *tables* (not just sheets). The Excel Online connector's "Add a row into
a table" action can only target a real table object, so a workbook of bare ranges silently
fails at run time with a message that does not say that.

    python3 tools/make-metrics-workbook.py [-o build/Metrics.xlsx] [--sample]

Upload the result to /AgentFiles/Metrics.xlsx (provision-sharepoint.ps1 does this for you).
"""

import argparse
import datetime as dt
import os
import random

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

HEADER_FILL = PatternFill("solid", fgColor="1A2126")
HEADER_FONT = Font(color="FFFFFF", bold=True, size=10)

# (sheet, table, [(column, width)]) — column names are the exact keys the flow definitions
# send in their "Add a row" item objects. Renaming one here breaks that flow silently.
SPECS = [
    (
        "Ranks", "tblRanks",
        [("date", 12), ("client", 16), ("keyword", 30), ("city", 14), ("type", 10),
         ("position", 10), ("previous", 10), ("delta", 8), ("priority", 9)],
    ),
    (
        "Reviews", "tblReviews",
        [("date", 12), ("client", 16), ("rating", 9), ("count", 9),
         ("new_this_week", 14), ("unanswered", 12)],
    ),
    (
        "Ads", "tblAds",
        [("date", 12), ("account", 26), ("cost", 12), ("conversions", 13),
         ("clicks", 10), ("disapproved_count", 18)],
    ),
]

README_LINES = [
    ("TaaSFlow — Metrics.xlsx", True),
    ("", False),
    ("Written by:", True),
    ("  tblRanks    Bot 20 (Rank Tracker), Mondays 06:00 — one row per keyword per week", False),
    ("  tblReviews  Bot 19 (Review Sentinel), daily, only when a client has new reviews", False),
    ("  tblAds      Bot 21 (Ad Watchdog), daily, one row per Google Ads account", False),
    ("", False),
    ("Read by:", True),
    ("  Bot 12 (client reports) · Bot 20's monthly summary · docs/cost-model.md", False),
    ("", False),
    ("Rules:", True),
    ("  1. Do not rename columns or tables. The flows address them by these exact names.", False),
    ("  2. Do not sort or filter in place — add a PivotTable on a new sheet instead.", False),
    ("     The connector appends to the end of the table; a manual sort is safe, but a", False),
    ("     manual row deletion in the middle will orphan a week of history.", False),
    ("  3. position = 0 means 'not found in the top 20'. It is never blank, because a", False),
    ("     blank makes every downstream average quietly wrong.", False),
    ("  4. delta = previous - position, so positive means improvement. Any delta that", False),
    ("     involves a 0 is recorded as 0 — 'fell out of the results' is a drop event,", False),
    ("     not a numeric slide.", False),
]


def style_header(ws, columns):
    for idx, (name, width) in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=idx, value=name)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center")
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A2"


def add_table(ws, name, columns, row_count):
    ref = f"A1:{get_column_letter(len(columns))}{max(row_count + 1, 2)}"
    table = Table(displayName=name, ref=ref)
    table.tableStyleInfo = TableStyleInfo(
        name="TableStyleLight1", showRowStripes=True, showColumnStripes=False
    )
    ws.add_table(table)


def sample_rows(table_name, today):
    """A week of plausible rows, so a new workbook can be smoke-tested before any bot runs."""
    if table_name == "tblRanks":
        rows = []
        keywords = [("roofer near me", "Franklin", 1), ("metal roofing", "Sylva", 2),
                    ("roof repair", "Highlands", 2)]
        for weeks_ago in (2, 1, 0):
            day = today - dt.timedelta(weeks=weeks_ago)
            for kw, city, pri in keywords:
                prev = random.randint(2, 9)
                pos = max(1, prev + random.randint(-2, 3))
                rows.append([day.isoformat(), "highlander", kw, city, "maps",
                             pos, prev, prev - pos, pri])
        return rows
    if table_name == "tblReviews":
        return [[(today - dt.timedelta(days=d)).isoformat(), "highlander",
                 4.8, 62 + d, 1 if d == 0 else 0, 1 if d == 0 else 0] for d in (2, 1, 0)]
    if table_name == "tblAds":
        return [[(today - dt.timedelta(days=d)).isoformat(), "Highlander Roofing",
                 round(random.uniform(80, 140), 2), round(random.uniform(1, 5), 1),
                 random.randint(20, 60), 0] for d in (2, 1, 0)]
    return []


def build(path, with_samples=False):
    wb = Workbook()
    wb.remove(wb.active)

    today = dt.date.today()
    for sheet_name, table_name, columns in SPECS:
        ws = wb.create_sheet(sheet_name)
        style_header(ws, columns)
        rows = sample_rows(table_name, today) if with_samples else []
        for row in rows:
            ws.append(row)
        add_table(ws, table_name, columns, len(rows))

    readme = wb.create_sheet("README")
    readme.column_dimensions["A"].width = 92
    for i, (text, bold) in enumerate(README_LINES, start=1):
        cell = readme.cell(row=i, column=1, value=text)
        if bold:
            cell.font = Font(bold=True)

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    wb.save(path)
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-o", "--out", default="build/Metrics.xlsx")
    ap.add_argument("--sample", action="store_true",
                    help="seed a few plausible rows so the workbook can be tested before any bot runs")
    args = ap.parse_args()

    path = build(args.out, args.sample)
    size = os.path.getsize(path)
    print(f"wrote {path} ({size:,} bytes)")
    for _, table, columns in SPECS:
        print(f"  {table:<12} {len(columns)} columns: {', '.join(c for c, _ in columns)}")
    print("\nUpload to /AgentFiles/Metrics.xlsx, then set taasflow_MetricsWorkbookPath to that path.")


if __name__ == "__main__":
    main()
