"""The nightly run.

Order matters and is deliberate:

  schema -> prove the workbook is writable -> replay parked writes -> export ->
  match -> apply the conflict table -> link -> create -> import -> log -> digest

Nothing is created in Attio until the workbook has proven it can hold the link
back, because a create we cannot record is a duplicate tomorrow.
"""

from __future__ import annotations

import datetime as _dt
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import notify
from .attio import filter_recent
from .diff import ATTIO_TO_RAID, RAID_TO_ATTIO, Change, compute_changes
from .digest import apply_decisions, load_decisions, write_digest
from .matching import Maybe, match
from .model import Item, iso_date
from .parked import ParkedWrites
from .parse import attio_task_to_item, compose_content
from .workbook import RaidWorkbook, WorkbookLocked


@dataclass
class RunResult:
    run_id: str
    dry_run: bool
    started_at: _dt.datetime
    workbook: str = ""
    linked: list[dict] = field(default_factory=list)
    updated: list[Change] = field(default_factory=list)
    blocked: list[Change] = field(default_factory=list)
    created: list[dict] = field(default_factory=list)
    imported: list[dict] = field(default_factory=list)
    maybes: list[Maybe] = field(default_factory=list)
    flags: list[dict] = field(default_factory=list)
    decisions_applied: list[dict] = field(default_factory=list)
    replayed: list[dict] = field(default_factory=list)
    log_entries: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def write_count(self) -> int:
        return len(self.updated) + len(self.created) + len(self.imported) + len(self.linked)

    def headline(self) -> str:
        prefix = "[DRY RUN] " if self.dry_run else ""
        return (
            f"{prefix}created {len(self.created)}, updated {len(self.updated)}, "
            f"imported {len(self.imported)}, linked {len(self.linked)}, "
            f"{len(self.maybes)} pair(s) need your eyes"
        )

    def summary(self) -> str:
        lines = [
            f"RAID ⇄ Attio sync — run {self.run_id}",
            self.headline(),
            "",
            f"workbook: {self.workbook}",
            f"raid rows: {self.counts.get('raid_rows', 0)}   "
            f"attio tasks: {self.counts.get('attio_tasks', 0)}   "
            f"matched: {self.counts.get('pairs', 0)}",
        ]

        def section(title: str, rows: list[str], limit: int = 12) -> None:
            if not rows:
                return
            lines.append("")
            lines.append(f"{title} ({len(rows)})")
            for row in rows[:limit]:
                lines.append(f"  - {row}")
            if len(rows) > limit:
                lines.append(f"  … and {len(rows) - limit} more")

        section("Updated", [c.describe() for c in self.updated])
        section("Created in Attio", [f"{c['raid_ref']} → {c['attio_id']}  {c['title']}" for c in self.created])
        section("Imported into RAID", [f"{i['raid_ref']} ← {i['attio_id']}  {i['title']}" for i in self.imported])
        section("Newly linked", [f"{l['raid_ref']} ↔ {l['attio_id']} (via {l['tier']})" for l in self.linked])
        section("Needs your eyes", [
            f"{m.raid.ref} '{m.raid.title}' ↔ {m.attio.ref} '{m.attio.title}'" for m in self.maybes
        ])
        section("Blocked by the API", [c.describe() for c in self.blocked])
        section("Flags", [f"{f.get('reason')}: {f.get('raid_ref') or f.get('ref') or f.get('client', '')}" for f in self.flags])
        section("Notes", self.notes)
        section("Errors", self.errors)

        if self.dry_run:
            lines.append("")
            lines.append("Dry run — nothing was written. Set dry_run=false in config to go live.")
        return "\n".join(lines)

    def to_json(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "dry_run": self.dry_run,
            "started_at": self.started_at.isoformat(),
            "counts": {
                **self.counts,
                "created": len(self.created),
                "updated": len(self.updated),
                "imported": len(self.imported),
                "linked": len(self.linked),
                "blocked": len(self.blocked),
                "maybes": len(self.maybes),
                "flags": len(self.flags),
                "writes": self.write_count,
            },
            "created": self.created,
            "imported": self.imported,
            "linked": self.linked,
            "updated": [
                {"ref": c.item_ref, "field": c.field, "old": str(c.old), "new": str(c.new),
                 "direction": c.direction}
                for c in self.updated
            ],
            "blocked": [
                {"ref": c.item_ref, "field": c.field, "reason": c.blocked} for c in self.blocked
            ],
            "flags": self.flags,
            "notes": self.notes,
            "errors": self.errors,
        }


class SyncEngine:
    def __init__(self, cfg, attio_client, now: _dt.datetime | None = None):
        self.cfg = cfg
        self.attio = attio_client
        self.now = now or _dt.datetime.now(_dt.timezone.utc)
        self.run_id = f"{self.now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:4]}"
        self.parked = ParkedWrites(cfg.state_dir / "parked-writes.json")

    # ---------- helpers ----------

    def _log(self, result: RunResult, direction: str, ref: str, field_name: str,
             old: Any, new: Any) -> None:
        result.log_entries.append(
            {
                "Timestamp": self.now.isoformat(),
                "Direction": direction,
                "ItemRef": ref,
                "Field": field_name,
                "Old": "" if old is None else str(old),
                "New": "" if new is None else str(new),
                "RunId": self.run_id,
            }
        )

    def _touch(self, wb: RaidWorkbook, item: Item) -> None:
        try:
            wb.set_field(item, "last_modified", self.now.replace(tzinfo=None))
        except Exception:  # a workbook without the column is not a failure
            pass

    # ---------- the run ----------

    def run(self) -> RunResult:
        cfg = self.cfg
        result = RunResult(
            run_id=self.run_id,
            dry_run=cfg.dry_run,
            started_at=self.now,
            workbook=str(cfg.workbook_path),
        )

        wb = RaidWorkbook(cfg.workbook_path, cfg.data).open()
        try:
            # 1. schema, and proof that the link column can persist ----------
            schema_changes = wb.ensure_schema()
            if schema_changes:
                result.notes.append(f"schema: added {', '.join(schema_changes)}")

            can_write = self._prove_writable(wb, result)

            # 2. replay anything a previous run left parked -------------------
            if can_write:
                self._replay_parked(wb, result)

            # 3. export both sides -------------------------------------------
            raid_items = wb.read_workplan()
            attio_tasks = self.attio.list_tasks()
            if not cfg.attio_cfg.get("full_scan", True):
                attio_tasks = filter_recent(
                    attio_tasks, cfg.attio_cfg["modified_window_hours"], self.now
                )
            attio_items = [attio_task_to_item(t) for t in attio_tasks]

            result.counts["raid_rows"] = len(raid_items)
            result.counts["attio_tasks"] = len(attio_items)
            self._export(raid_items, attio_items)

            # 4. match, then commit last night's answers ----------------------
            matched = match(raid_items, attio_items, cfg.data)
            result.decisions_applied = apply_decisions(matched, load_decisions(cfg))
            result.counts["pairs"] = len(matched.pairs)
            result.maybes = matched.maybes

            for stale in matched.stale_links:
                result.flags.append(stale)
            for ambiguous in matched.ambiguous_refs:
                result.flags.append(ambiguous)

            missing_clients = cfg.unresolved_clients(
                [i.client for i in matched.raid_only] + [a.client for a in matched.attio_only]
            )
            for client in missing_clients:
                result.flags.append(
                    {
                        "reason": "client not in config/clients.json — task will be created unlinked",
                        "client": client,
                    }
                )

            # 5. the conflict table -------------------------------------------
            changes = compute_changes(matched.pairs, cfg)
            result.blocked = [c for c in changes if c.blocked]
            applicable = [c for c in changes if not c.blocked]

            if not can_write:
                result.errors.append(
                    "workbook not writable — no writes attempted in either direction "
                    "(a write we cannot log to tblSyncLog is a silent change)"
                )
                result.maybes = matched.maybes
                self._finish(wb, result, wrote=False)
                return result

            self._apply_changes(wb, applicable, result)
            self._write_back_links(wb, matched.pairs, result)
            self._create_in_attio(wb, matched.raid_only, result)
            self._import_into_raid(wb, matched.attio_only, result)

            self._finish(wb, result, wrote=True)
            return result
        finally:
            wb.close()

    # ---------- steps ----------

    def _prove_writable(self, wb: RaidWorkbook, result: RunResult) -> bool:
        """Persist the schema now. If this fails, nothing else may write."""
        try:
            if self.cfg.dry_run:
                wb.check_writable()
            else:
                wb.save()
            return True
        except WorkbookLocked as exc:
            result.errors.append(f"workbook locked: {exc}")
            return False
        except Exception as exc:  # noqa: BLE001 - surfaced, not swallowed
            result.errors.append(f"could not prove workbook writable: {exc}")
            return False

    def _replay_parked(self, wb: RaidWorkbook, result: RunResult) -> None:
        for entry in self.parked.pending():
            if entry.get("kind") != "create_attio_task":
                self.parked.release(entry["id"])
                continue

            attio_id = entry.get("attio_id")
            row = entry.get("raid_row")
            if not attio_id:
                # The create may never have happened. Do not retry it here: if the
                # task exists it carries `RAID: <ref>` and tier 2 will find it.
                self.parked.release(entry["id"])
                result.replayed.append({**entry, "outcome": "released — tier 2 will re-pair"})
                continue

            if self.cfg.dry_run:
                result.replayed.append({**entry, "outcome": "would re-write AttioID"})
                continue

            ws_item = Item(source="raid", key=str(entry.get("raid_ref")), row=row)
            wb.set_field(ws_item, "attio_id", attio_id)
            try:
                wb.save()
            except WorkbookLocked as exc:
                result.errors.append(f"parked replay could not save: {exc}")
                return
            if wb.verify_persisted(row, "attio_id", attio_id):
                self.parked.release(entry["id"])
                result.replayed.append({**entry, "outcome": "AttioID recovered"})
                self._log(result, RAID_TO_ATTIO, str(entry.get("raid_ref")), "AttioID (recovered)",
                          "", attio_id)
            else:
                result.errors.append(
                    f"parked write for {entry.get('raid_ref')} still not persisting"
                )

    def _export(self, raid_items: list[Item], attio_items: list[Item]) -> None:
        payload = {
            "run_id": self.run_id,
            "exported_at": self.now.isoformat(),
            "raid": [i.to_json() for i in raid_items],
            "attio": [i.to_json() for i in attio_items],
        }
        path = self.cfg.export_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2))

    def _apply_changes(self, wb: RaidWorkbook, changes: list[Change], result: RunResult) -> None:
        for change in changes:
            if self.cfg.dry_run:
                result.updated.append(change)
                self._log(result, change.direction, change.item_ref, change.field,
                          change.old, change.new)
                continue

            if change.target == "raid":
                wb.set_field(change.pair.raid, change.logical, change.new)
                self._touch(wb, change.pair.raid)
            else:
                try:
                    self.attio.update_task(
                        change.pair.attio.key,
                        **{change.api_field: change.pair.raid.due
                           if change.api_field == "deadline_at" else change.new},
                    )
                except Exception as exc:  # noqa: BLE001
                    result.errors.append(f"attio update failed for {change.item_ref}: {exc}")
                    continue

            result.updated.append(change)
            self._log(result, change.direction, change.item_ref, change.field,
                      change.old, change.new)

    def _write_back_links(self, wb: RaidWorkbook, pairs, result: RunResult) -> None:
        """A new link is what makes the next run cheap — record it every time."""
        for pair in pairs:
            if not pair.newly_linked or pair.raid.attio_id == pair.attio.key:
                continue
            entry = {
                "raid_ref": pair.raid.ref,
                "attio_id": pair.attio.key,
                "tier": pair.tier,
                "title": pair.raid.title,
            }
            if self.cfg.dry_run:
                result.linked.append(entry)
                self._log(result, RAID_TO_ATTIO, pair.raid.ref, "AttioID", "", pair.attio.key)
                continue

            wb.set_field(pair.raid, "attio_id", pair.attio.key)
            self._touch(wb, pair.raid)
            result.linked.append(entry)
            self._log(result, RAID_TO_ATTIO, pair.raid.ref, "AttioID", "", pair.attio.key)

    def _create_in_attio(self, wb: RaidWorkbook, rows: list[Item], result: RunResult) -> None:
        create_cfg = self.cfg.get("create", {})
        for item in rows:
            if item.done and not create_cfg.get("for_done_rows", False):
                continue
            if not item.title:
                result.flags.append(
                    {"reason": "RAID row has no title — not created", "raid_ref": item.ref}
                )
                continue

            content = compose_content(item)
            record_id = self.cfg.client_record_id(item.client)

            if self.cfg.dry_run:
                result.created.append(
                    {"raid_ref": item.ref, "attio_id": "(dry-run)", "title": item.title,
                     "linked_record_id": record_id}
                )
                self._log(result, RAID_TO_ATTIO, item.ref, "created", "", "(dry-run)")
                continue

            # Park the intent before the create, so a crash cannot lose the id.
            entry_id = self.parked.park(
                "create_attio_task", raid_ref=item.ref, raid_row=item.row, content=content
            )
            try:
                task = self.attio.create_task(
                    content=content,
                    deadline_at=item.due,
                    linked_record_id=record_id,
                    linked_object=self.cfg.clients_object if record_id else None,
                    assignees=[self.cfg.attio_cfg["default_assignee"]]
                    if self.cfg.attio_cfg.get("default_assignee")
                    else None,
                )
            except Exception as exc:  # noqa: BLE001
                result.errors.append(f"attio create failed for {item.ref}: {exc}")
                self.parked.release(entry_id)
                continue

            attio_id = task["task_id"]
            self.parked.record_attio_id(entry_id, attio_id)

            wb.set_field(item, "attio_id", attio_id)
            self._touch(wb, item)
            try:
                wb.save()
            except WorkbookLocked as exc:
                result.errors.append(
                    f"created {attio_id} for {item.ref} but the workbook locked before the "
                    f"link was saved — parked for replay ({exc})"
                )
                continue

            if wb.verify_persisted(item.row, "attio_id", attio_id):
                self.parked.release(entry_id)
            else:
                result.errors.append(
                    f"AttioID for {item.ref} did not read back — left parked for next run"
                )

            result.created.append(
                {"raid_ref": item.ref, "attio_id": attio_id, "title": item.title,
                 "linked_record_id": record_id}
            )
            self._log(result, RAID_TO_ATTIO, item.ref, "created", "", attio_id)

    def _import_into_raid(self, wb: RaidWorkbook, tasks: list[Item], result: RunResult) -> None:
        import_cfg = self.cfg.get("import", {})
        prefix = import_cfg.get("ref_prefix", "SYNC-")
        added_by = import_cfg.get("added_by", "sync")
        status_cfg = self.cfg.status_cfg

        for item in tasks:
            if item.done and not import_cfg.get("include_done", True):
                continue
            if not item.title:
                result.flags.append(
                    {"reason": "Attio task has no parsable title — not imported",
                     "attio_id": item.key}
                )
                continue

            if self.cfg.dry_run:
                result.imported.append(
                    {"raid_ref": f"({prefix}next)", "attio_id": item.key, "title": item.title}
                )
                self._log(result, ATTIO_TO_RAID, item.key, "imported", "", f"({prefix}next)")
                continue

            ref = wb.next_import_ref(prefix)
            wb.append_workplan_row(
                {
                    "ref": ref,
                    "client": item.client,
                    "title": item.title,
                    "description": item.description,
                    "owner": item.owner,
                    "due": item.due,
                    "status": status_cfg["done_default"] if item.done else status_cfg["open_default"],
                    "attio_id": item.key,
                    "added_by": added_by,
                    "last_modified": self.now.replace(tzinfo=None),
                }
            )
            result.imported.append({"raid_ref": ref, "attio_id": item.key, "title": item.title})
            self._log(result, ATTIO_TO_RAID, ref, "imported", "", item.key)

    def _finish(self, wb: RaidWorkbook, result: RunResult, wrote: bool) -> None:
        if wrote and not self.cfg.dry_run and result.log_entries:
            wb.log_rows(result.log_entries)
            try:
                wb.save()
            except WorkbookLocked as exc:
                result.errors.append(f"could not save sync log: {exc}")

        write_digest(result, self.cfg)
        state = self.cfg.state_dir
        (state / f"run-{self.run_id}.json").write_text(json.dumps(result.to_json(), indent=2))
        (state / "last-run.json").write_text(json.dumps(result.to_json(), indent=2))

        summary = result.summary()
        delivered = notify.deliver(summary, self.cfg, self.run_id)
        result.notes.append(f"summary delivered to: {', '.join(delivered)}")
