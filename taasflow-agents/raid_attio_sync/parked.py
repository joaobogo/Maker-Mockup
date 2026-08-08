"""Parked writes — the anti-duplicate journal.

Creating an Attio task and recording its id in the workbook are two operations
against two systems. If the second fails, the next run cannot see the task and
creates it again. So the intent is written to disk *before* the Attio call and
only cleared once the AttioID has been read back off the saved workbook.

Anything still parked at the start of a run is a previous run that did not
finish, and is replayed before any new work.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import uuid
from pathlib import Path


class ParkedWrites:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # ---------- storage ----------

    def _read(self) -> list[dict]:
        if not self.path.exists():
            return []
        try:
            return json.loads(self.path.read_text()) or []
        except json.JSONDecodeError:
            corrupt = self.path.with_suffix(".corrupt.json")
            self.path.replace(corrupt)
            return []

    def _write(self, entries: list[dict]) -> None:
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w") as handle:
            json.dump(entries, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(self.path)

    # ---------- api ----------

    def pending(self) -> list[dict]:
        return self._read()

    def park(self, kind: str, **payload) -> str:
        entry_id = uuid.uuid4().hex[:12]
        entries = self._read()
        entries.append(
            {
                "id": entry_id,
                "kind": kind,
                "parked_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
                "attio_id": None,
                **payload,
            }
        )
        self._write(entries)
        return entry_id

    def record_attio_id(self, entry_id: str, attio_id: str) -> None:
        entries = self._read()
        for entry in entries:
            if entry["id"] == entry_id:
                entry["attio_id"] = attio_id
        self._write(entries)

    def release(self, entry_id: str) -> None:
        self._write([e for e in self._read() if e["id"] != entry_id])

    def clear(self) -> None:
        self._write([])
