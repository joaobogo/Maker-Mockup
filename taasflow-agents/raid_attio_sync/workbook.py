"""RAID workbook access.

Two things matter here beyond reading and writing cells:

1. The workbook is the side that can be locked (someone has it open in Excel).
   Every write path has to fail loudly and early rather than half-way through.
2. `AttioID` is the link column. If it does not persist, the next run cannot
   tell that a task already exists and would create a duplicate. So the column
   is proven writable *before* anything is created in Attio.
"""

from __future__ import annotations

import datetime as _dt
import shutil
from pathlib import Path
from typing import Any, Iterable

from openpyxl import Workbook, load_workbook

from .model import Item, is_done, normalize_text, to_date, to_datetime


class WorkbookLocked(RuntimeError):
    """The workbook cannot be written right now (open in Excel, or read-only)."""


class WorkbookSchemaError(RuntimeError):
    pass


SYNC_LOG_HEADERS = ["Timestamp", "Direction", "ItemRef", "Field", "Old", "New", "RunId"]


class RaidWorkbook:
    def __init__(self, path: str | Path, cfg):
        self.path = Path(path)
        self.cfg = cfg
        self.wb: Workbook | None = None
        self._dirty = False

    # ---------- lifecycle ----------

    def open(self) -> "RaidWorkbook":
        if not self.path.exists():
            raise FileNotFoundError(f"workbook not found: {self.path}")
        self.wb = load_workbook(self.path)
        return self

    def close(self) -> None:
        if self.wb is not None:
            self.wb.close()
            self.wb = None

    def __enter__(self) -> "RaidWorkbook":
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------- locking ----------

    @property
    def lock_file(self) -> Path:
        return self.path.with_name(f"~${self.path.name}")

    def check_writable(self) -> None:
        """Raise WorkbookLocked unless we can actually write the file."""
        if self.lock_file.exists():
            raise WorkbookLocked(
                f"Excel lock file present ({self.lock_file.name}) — workbook is open. "
                "No writes attempted."
            )
        try:
            with open(self.path, "r+b"):
                pass
        except (PermissionError, OSError) as exc:
            raise WorkbookLocked(f"workbook is not writable: {exc}") from exc

    # ---------- sheets & headers ----------

    def sheet(self, kind: str, required: bool = True):
        names = [self.cfg["sheets"][kind], *self.cfg.get("sheet_aliases", {}).get(kind, [])]
        wanted = {normalize_text(n) for n in names}
        for ws in self.wb.worksheets:
            if normalize_text(ws.title) in wanted:
                return ws
        if required:
            raise WorkbookSchemaError(
                f"no sheet for '{kind}' — looked for {names}, workbook has "
                f"{[ws.title for ws in self.wb.worksheets]}"
            )
        return None

    @staticmethod
    def headers(ws) -> dict[str, int]:
        out: dict[str, int] = {}
        for idx, cell in enumerate(ws[1], start=1):
            if cell.value not in (None, ""):
                out.setdefault(normalize_text(cell.value), idx)
        return out

    def col(self, ws, name: str) -> int | None:
        return self.headers(ws).get(normalize_text(name))

    def add_column(self, ws, name: str) -> int:
        existing = self.headers(ws)
        key = normalize_text(name)
        if key in existing:
            return existing[key]
        idx = (max(existing.values()) + 1) if existing else 1
        ws.cell(row=1, column=idx, value=name)
        self._dirty = True
        return idx

    def last_data_row(self, ws, key_cols: Iterable[int]) -> int:
        key_cols = list(key_cols)
        last = 1
        for row in range(2, ws.max_row + 1):
            if any(ws.cell(row=row, column=c).value not in (None, "") for c in key_cols):
                last = row
        return last

    # ---------- schema ----------

    def ensure_schema(self) -> list[str]:
        """Add AttioID/AddedBy columns and the sync log tab. Returns what changed."""
        changes: list[str] = []
        cols = self.cfg["columns"]

        wp = self.sheet("workplan")
        for logical in ("attio_id", "added_by"):
            name = cols["workplan"][logical]
            if normalize_text(name) not in self.headers(wp):
                self.add_column(wp, name)
                changes.append(f"{wp.title}.{name}")

        crm = self.sheet("crm", required=False)
        if crm is not None:
            name = cols["crm"]["attio_id"]
            if normalize_text(name) not in self.headers(crm):
                self.add_column(crm, name)
                changes.append(f"{crm.title}.{name}")

        log = self.sheet("synclog", required=False)
        if log is None:
            log = self.wb.create_sheet(self.cfg["sheets"]["synclog"])
            for idx, header in enumerate(cols.get("synclog", SYNC_LOG_HEADERS), start=1):
                log.cell(row=1, column=idx, value=header)
            self._dirty = True
            changes.append(f"created {log.title}")

        return changes

    # ---------- reading ----------

    def read_workplan(self) -> list[Item]:
        ws = self.sheet("workplan")
        cols = self.cfg["columns"]["workplan"]
        head = self.headers(ws)
        status_cfg = self.cfg["status"]

        def idx(logical: str) -> int | None:
            return head.get(normalize_text(cols[logical]))

        ref_i = idx("ref")
        if ref_i is None:
            raise WorkbookSchemaError(
                f"'{cols['ref']}' column not found on {ws.title}; headers = {sorted(head)}"
            )

        items: list[Item] = []
        for row in range(2, ws.max_row + 1):
            def val(logical: str) -> Any:
                i = idx(logical)
                return ws.cell(row=row, column=i).value if i else None

            ref = val("ref")
            title = val("title")
            if ref in (None, "") and title in (None, ""):
                continue

            attio_id = val("attio_id")
            items.append(
                Item(
                    source="raid",
                    key=str(ref) if ref not in (None, "") else f"row{row}",
                    client=str(val("client") or "").strip(),
                    title=str(title or "").strip(),
                    description=str(val("description") or "").strip(),
                    owner=str(val("owner") or "").strip(),
                    due=to_date(val("due")),
                    done=is_done(val("status"), status_cfg),
                    attio_id=str(attio_id).strip() if attio_id not in (None, "") else None,
                    raid_ref=str(ref).strip() if ref not in (None, "") else None,
                    raid_refs=[str(ref).strip()] if ref not in (None, "") else [],
                    row=row,
                    added_by=str(val("added_by") or "").strip(),
                    modified_at=to_datetime(val("last_modified")),
                    raw={"status_value": val("status")},
                )
            )
        return items

    def read_crm_clients(self) -> dict[str, str]:
        """Client -> Attio record id, as recorded in tblCRM (optional override)."""
        crm = self.sheet("crm", required=False)
        if crm is None:
            return {}
        cols = self.cfg["columns"]["crm"]
        head = self.headers(crm)
        c_i = head.get(normalize_text(cols["client"]))
        r_i = head.get(normalize_text(cols["attio_record_id"]))
        if not c_i or not r_i:
            return {}
        out: dict[str, str] = {}
        for row in range(2, crm.max_row + 1):
            client = crm.cell(row=row, column=c_i).value
            record = crm.cell(row=row, column=r_i).value
            if client and record:
                out[str(client).strip()] = str(record).strip()
        return out

    # ---------- writing ----------

    def set_field(self, item: Item, logical: str, value: Any) -> None:
        ws = self.sheet("workplan")
        cols = self.cfg["columns"]["workplan"]
        idx = self.col(ws, cols[logical]) or self.add_column(ws, cols[logical])
        # Assign through .value: ws.cell(..., value=None) is a no-op in openpyxl,
        # so clearing a field would silently do nothing.
        ws.cell(row=item.row, column=idx).value = value
        self._dirty = True

    def read_field(self, row: int, logical: str) -> Any:
        ws = self.sheet("workplan")
        cols = self.cfg["columns"]["workplan"]
        idx = self.col(ws, cols[logical])
        return ws.cell(row=row, column=idx).value if idx else None

    def append_workplan_row(self, values: dict[str, Any]) -> int:
        """Append a row keyed by logical column name. Returns the row index."""
        ws = self.sheet("workplan")
        cols = self.cfg["columns"]["workplan"]
        head = self.headers(ws)
        ref_i = head[normalize_text(cols["ref"])]
        title_i = head.get(normalize_text(cols["title"]), ref_i)
        row = self.last_data_row(ws, [ref_i, title_i]) + 1

        for logical, value in values.items():
            name = cols.get(logical, logical)
            idx = self.col(ws, name) or self.add_column(ws, name)
            ws.cell(row=row, column=idx).value = value
        self._dirty = True
        return row

    def next_import_ref(self, prefix: str) -> str:
        ws = self.sheet("workplan")
        cols = self.cfg["columns"]["workplan"]
        ref_i = self.col(ws, cols["ref"])
        highest = 0
        for row in range(2, ws.max_row + 1):
            value = ws.cell(row=row, column=ref_i).value
            if value and str(value).upper().startswith(prefix.upper()):
                tail = str(value)[len(prefix):]
                if tail.isdigit():
                    highest = max(highest, int(tail))
        return f"{prefix}{highest + 1:03d}"

    def log_rows(self, entries: list[dict]) -> None:
        if not entries:
            return
        ws = self.sheet("synclog", required=False)
        if ws is None:
            self.ensure_schema()
            ws = self.sheet("synclog")
        headers = self.cfg["columns"].get("synclog", SYNC_LOG_HEADERS)
        head = self.headers(ws)
        if not head:
            for idx, header in enumerate(headers, start=1):
                ws.cell(row=1, column=idx, value=header)
            head = self.headers(ws)

        row = self.last_data_row(ws, list(head.values())) + 1
        for entry in entries:
            for header in headers:
                idx = head.get(normalize_text(header))
                if idx:
                    ws.cell(row=row, column=idx).value = entry.get(header, "")
            row += 1
        self._dirty = True

    # ---------- persistence ----------

    def backup(self) -> Path:
        stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        target = self.path.with_name(f"{self.path.stem}.{stamp}.bak{self.path.suffix}")
        shutil.copy2(self.path, target)
        return target

    def save(self) -> None:
        if self.wb is None:
            return
        self.check_writable()
        self.wb.save(self.path)
        self._dirty = False

    def verify_persisted(self, row: int, logical: str, expected: Any) -> bool:
        """Re-read the file from disk and confirm a value actually landed."""
        cols = self.cfg["columns"]["workplan"]
        probe = load_workbook(self.path)
        try:
            names = [self.cfg["sheets"]["workplan"], *self.cfg.get("sheet_aliases", {}).get("workplan", [])]
            wanted = {normalize_text(n) for n in names}
            ws = next((w for w in probe.worksheets if normalize_text(w.title) in wanted), None)
            if ws is None:
                return False
            head = {normalize_text(c.value): i for i, c in enumerate(ws[1], 1) if c.value}
            idx = head.get(normalize_text(cols[logical]))
            if not idx:
                return False
            return str(ws.cell(row=row, column=idx).value or "") == str(expected or "")
        finally:
            probe.close()


def create_workbook(path: str | Path, cfg) -> Path:
    """Create an empty workbook with the expected tabs (used by fixtures/tests)."""
    path = Path(path)
    wb = Workbook()
    cols = cfg["columns"]

    wp = wb.active
    wp.title = cfg["sheets"]["workplan"]
    for idx, logical in enumerate(
        ["ref", "client", "title", "description", "owner", "due", "status", "attio_id", "added_by", "last_modified"],
        start=1,
    ):
        wp.cell(row=1, column=idx, value=cols["workplan"][logical])

    crm = wb.create_sheet(cfg["sheets"]["crm"])
    for idx, logical in enumerate(["client", "attio_record_id", "attio_id"], start=1):
        crm.cell(row=1, column=idx, value=cols["crm"][logical])

    log = wb.create_sheet(cfg["sheets"]["synclog"])
    for idx, header in enumerate(cols.get("synclog", SYNC_LOG_HEADERS), start=1):
        log.cell(row=1, column=idx, value=header)

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    wb.close()
    return path
