"""The conflict table, as code.

The winners are config, not judgement. Anything this module cannot express --
including a change whose target field the Attio API refuses to update -- becomes
a digest entry rather than an improvised decision.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .matching import Pair
from .model import normalize_text
from .parse import sanitize_title

RAID_TO_ATTIO = "raid→attio"
ATTIO_TO_RAID = "attio→raid"


@dataclass
class Change:
    direction: str
    target: str            # "raid" | "attio"
    item_ref: str
    field: str             # label written to tblSyncLog.Field
    old: Any
    new: Any
    pair: Pair
    logical: str | None = None    # workbook column, when target == "raid"
    api_field: str | None = None  # Attio field, when target == "attio"
    blocked: str | None = None

    @property
    def applied(self) -> bool:
        return self.blocked is None

    def describe(self) -> str:
        arrow = f"{self.old or '—'} -> {self.new or '—'}"
        suffix = f"  [BLOCKED: {self.blocked}]" if self.blocked else ""
        return f"{self.item_ref}  {self.field}: {arrow}{suffix}"


def _status_label(done: bool, status_cfg: dict) -> str:
    return status_cfg["done_default"] if done else status_cfg["open_default"]


def compute_changes(pairs: list[Pair], cfg) -> list[Change]:
    rules = cfg.conflict_rules
    status_cfg = cfg.status_cfg
    changes: list[Change] = []

    for pair in pairs:
        raid, attio = pair.raid, pair.attio

        # --- status / done-ness: Attio wins ---------------------------------
        if rules.get("status") == "attio" and raid.done != attio.done:
            changes.append(
                Change(
                    direction=ATTIO_TO_RAID,
                    target="raid",
                    item_ref=raid.ref,
                    field="Status",
                    old=raid.raw.get("status_value") or _status_label(raid.done, status_cfg),
                    new=_status_label(attio.done, status_cfg),
                    logical="status",
                    pair=pair,
                )
            )

        # --- due date: RAID wins --------------------------------------------
        if rules.get("due") == "raid" and raid.due != attio.due:
            changes.append(
                Change(
                    direction=RAID_TO_ATTIO,
                    target="attio",
                    item_ref=raid.ref,
                    field="Due",
                    old=attio.due.isoformat() if attio.due else "",
                    new=raid.due.isoformat() if raid.due else "",
                    api_field="deadline_at",
                    pair=pair,
                    blocked=(
                        None
                        if cfg.attio_field_writable("deadline_at")
                        else "attio field not writable"
                    ),
                )
            )

        # --- title: RAID wins (lives inside task content) --------------------
        # Compare the *sanitized* RAID title: that is what would be written into
        # task content, so comparing anything else reports a diff on every run.
        if rules.get("title") == "raid" and normalize_text(sanitize_title(raid.title)) != normalize_text(attio.title):
            changes.append(
                Change(
                    direction=RAID_TO_ATTIO,
                    target="attio",
                    item_ref=raid.ref,
                    field="Title",
                    old=attio.title,
                    new=raid.title,
                    api_field="content",
                    pair=pair,
                    blocked=(
                        None
                        if cfg.attio_field_writable("content")
                        else "Attio task content is not updatable via the API"
                    ),
                )
            )

        # --- description: RAID wins, compared only when configured -----------
        if (
            cfg.get("compare_description")
            and rules.get("description") == "raid"
            and normalize_text(raid.description) != normalize_text(attio.description)
        ):
            changes.append(
                Change(
                    direction=RAID_TO_ATTIO,
                    target="attio",
                    item_ref=raid.ref,
                    field="Description",
                    old=attio.description,
                    new=raid.description,
                    api_field="content",
                    pair=pair,
                    blocked=(
                        None
                        if cfg.attio_field_writable("content")
                        else "Attio task content is not updatable via the API"
                    ),
                )
            )

        # --- owner: RAID wins unless blank -----------------------------------
        if rules.get("owner") == "raid_unless_blank":
            raid_owner, attio_owner = raid.owner.strip(), attio.owner.strip()
            if not raid_owner and attio_owner:
                changes.append(
                    Change(
                        direction=ATTIO_TO_RAID,
                        target="raid",
                        item_ref=raid.ref,
                        field="Owner",
                        old=raid_owner,
                        new=attio_owner,
                        logical="owner",
                        pair=pair,
                    )
                )
            elif raid_owner and normalize_text(raid_owner) != normalize_text(attio_owner):
                changes.append(
                    Change(
                        direction=RAID_TO_ATTIO,
                        target="attio",
                        item_ref=raid.ref,
                        field="Owner",
                        old=attio_owner,
                        new=raid_owner,
                        api_field="content",
                        pair=pair,
                        blocked=(
                            None
                            if cfg.attio_field_writable("content")
                            else "Attio task content is not updatable via the API"
                        ),
                    )
                )

    return changes
