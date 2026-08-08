"""RAID CRM tab access layer.

Pluggable so the same engine runs against a local CSV working copy today and
against the real workbook the moment a readable copy or a Graph token exists.
Stdlib only; openpyxl is imported lazily and only for `mode: xlsx`.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
from typing import Any

ROW_INDEX = "_row_index"

# Excel's day 0. Excel wrongly treats 1900 as a leap year, so serials >= 61
# are offset by one against the real calendar; the -2 below absorbs that.
_EXCEL_EPOCH = dt.date(1900, 1, 1)

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%d-%m-%Y",
    "%d %b %Y",
    "%d %B %Y",
)


def parse_date(value: Any) -> dt.date | None:
    """Best-effort date parse. Returns None for blanks/unparseable values.

    Accepts date/datetime objects, ISO-ish strings in several orders, and raw
    Excel serial numbers (which is what a workbook export hands back).
    """
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, (int, float)):
        return _from_excel_serial(float(value))

    text = str(value).strip()
    if not text:
        return None

    # An ISO timestamp: keep the date half.
    iso_head = text.split("T")[0].split(" ")[0]
    for candidate in (text, iso_head):
        for fmt in _DATE_FORMATS:
            try:
                return dt.datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue

    if re.fullmatch(r"\d+(\.\d+)?", text):
        return _from_excel_serial(float(text))
    return None


def _from_excel_serial(serial: float) -> dt.date | None:
    if serial <= 0:
        return None
    return _EXCEL_EPOCH + dt.timedelta(days=int(serial) - 2)


def format_date(value: dt.date) -> str:
    return value.isoformat()


class CrmSource:
    """Common interface: read_rows() then update_row() by row index."""

    def read_rows(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def update_row(self, row_index: int, updates: dict[str, Any]) -> None:
        raise NotImplementedError


_OVERFLOW = "__overflow__"


class CsvSource(CrmSource):
    def __init__(self, path: str):
        self.path = path

    def _read_raw(self) -> tuple[list[str], list[dict[str, Any]]]:
        """Read the CSV, healing rows whose last column holds unquoted commas.

        A human editing Notes in a text editor will sooner or later type a comma
        without quoting it. csv would push the tail into a restkey and, on the
        next write, blow up on an unknown field. Instead of failing the run over
        someone's punctuation, stitch the overflow back onto the final column —
        writing the file back out then normalises the quoting for good.
        """
        if not os.path.exists(self.path):
            raise FileNotFoundError(
                f"CRM source not found: {self.path}\n"
                "Copy data/crm.sample.csv to data/crm.csv, or export the RAID CRM tab there."
            )
        with open(self.path, newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle, restkey=_OVERFLOW)
            fieldnames = [f for f in (reader.fieldnames or []) if f]
            rows = []
            for row in reader:
                overflow = row.pop(_OVERFLOW, None)
                clean = {k: v for k, v in row.items() if k}
                if overflow and fieldnames:
                    last = fieldnames[-1]
                    tail = ",".join(str(p) for p in overflow)
                    clean[last] = f"{clean.get(last) or ''},{tail}"
                rows.append({k: (v if v is not None else "") for k, v in clean.items()})
            return fieldnames, rows

    def read_rows(self) -> list[dict[str, Any]]:
        _, rows = self._read_raw()
        out = []
        for offset, row in enumerate(rows):
            clean = {k: (v.strip() if isinstance(v, str) else v) for k, v in row.items()}
            clean[ROW_INDEX] = offset
            out.append(clean)
        return out

    def update_row(self, row_index: int, updates: dict[str, Any]) -> None:
        fieldnames, rows = self._read_raw()

        if row_index >= len(rows):
            raise IndexError(f"row {row_index} beyond CRM of {len(rows)} rows")

        unknown = [k for k in updates if k not in fieldnames]
        if unknown:
            raise KeyError(f"column(s) not in CRM: {', '.join(unknown)}")

        rows[row_index].update({k: _stringify(v) for k, v in updates.items()})

        tmp = f"{self.path}.tmp"
        with open(tmp, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        os.replace(tmp, self.path)  # atomic; a crash mid-write never truncates the CRM


class XlsxSource(CrmSource):
    """Reads/writes the CRM sheet of a local .xlsx copy of the RAID."""

    def __init__(self, path: str, sheet: str, table: str | None = None):
        self.path = path
        self.sheet = sheet
        self.table = table

    def _load(self):
        try:
            import openpyxl  # noqa: PLC0415  (optional dependency, only this mode needs it)
        except ImportError as exc:
            raise RuntimeError(
                "source.mode is 'xlsx' but openpyxl is not installed. "
                "Run `pip install openpyxl`, or switch source.mode to 'csv'."
            ) from exc
        if not os.path.exists(self.path):
            raise FileNotFoundError(f"RAID workbook not found: {self.path}")
        return openpyxl.load_workbook(self.path)

    def _sheet_of(self, workbook):
        if self.sheet in workbook.sheetnames:
            return workbook[self.sheet]
        raise KeyError(f"sheet {self.sheet!r} not in workbook (have: {workbook.sheetnames})")

    def read_rows(self) -> list[dict[str, Any]]:
        workbook = self._load()
        sheet = self._sheet_of(workbook)
        grid = list(sheet.iter_rows(values_only=True))
        if not grid:
            return []
        header = [str(c).strip() if c is not None else "" for c in grid[0]]
        rows = []
        for offset, raw in enumerate(grid[1:]):
            if all(c is None or str(c).strip() == "" for c in raw):
                continue
            row = {header[i]: raw[i] for i in range(min(len(header), len(raw))) if header[i]}
            row[ROW_INDEX] = offset
            rows.append(row)
        return rows

    def update_row(self, row_index: int, updates: dict[str, Any]) -> None:
        workbook = self._load()
        sheet = self._sheet_of(workbook)
        header = [
            str(c).strip() if c is not None else ""
            for c in next(sheet.iter_rows(min_row=1, max_row=1, values_only=True))
        ]
        for column, value in updates.items():
            if column not in header:
                raise KeyError(f"column {column!r} not in sheet {self.sheet!r}")
            # +1 for 1-based cells, +1 more to step past the header row.
            sheet.cell(row=row_index + 2, column=header.index(column) + 1).value = _stringify(value)
        workbook.save(self.path)


def _stringify(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return format_date(value.date())
    if isinstance(value, dt.date):
        return format_date(value)
    return value


def load_config(config_dir: str) -> dict[str, Any]:
    with open(os.path.join(config_dir, "crm.json"), encoding="utf-8") as handle:
        crm = json.load(handle)
    with open(os.path.join(config_dir, "stages.json"), encoding="utf-8") as handle:
        stages = json.load(handle)
    return {"crm": crm, "stages": stages}


def build_source(crm_config: dict[str, Any], base_dir: str) -> CrmSource:
    source = crm_config["source"]
    mode = source.get("mode", "csv")

    def resolve(path: str) -> str:
        return path if os.path.isabs(path) else os.path.join(base_dir, path)

    if mode == "csv":
        return CsvSource(resolve(source["csv_path"]))
    if mode == "xlsx":
        return XlsxSource(
            resolve(source["xlsx_path"]), source.get("xlsx_sheet", "CRM"), source.get("xlsx_table")
        )
    if mode == "graph":
        raise RuntimeError(
            "source.mode 'graph' needs a Graph token with Files.ReadWrite. "
            "See scripts/graph.sh and README 'Wiring the RAID'."
        )
    raise ValueError(f"unknown source.mode: {mode!r}")
