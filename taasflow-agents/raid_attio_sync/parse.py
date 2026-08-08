"""Parse and compose Attio task content.

The team already writes tasks in a fixed shape:

    [A-152 · FLOW COMPANIES · CRITICAL] Decide interim social ownership. Context...
    | Owner: Chris / João | Deliverable: named interim owner
    | Done when: the gate has an accountable person | RAID: RSK-020

That shape is worth a lot: it carries the client and the RAID ref, which turns
most of the nightly reconcile into an exact-key join instead of fuzzy matching.
"""

from __future__ import annotations

import re

from .model import ACTION_ID_RE, Item, extract_raid_refs, to_date

HEADER_RE = re.compile(r"^\s*\[([^\]]*)\]\s*(.*)$", re.S)
FIELD_RE = re.compile(r"^([A-Za-z][A-Za-z\- ]{0,28}?)\s*:\s*(.*)$", re.S)
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

FLAG_TOKENS = (
    "CRITICAL",
    "URGENT",
    "ESCALATED",
    "ESCALATION",
    "UNASSIGNED",
    "BLOCKED",
    "NEEDS AN OWNER",
    "ON HOLD",
)

TITLE_MAX = 160

# Field labels we understand. Anything else is preserved in `extras` so a
# round-trip never silently drops an operator's note.
KNOWN_FIELDS = {"owner", "deliverable", "done when", "raid"}


def _is_flag(segment: str) -> bool:
    upper = segment.upper()
    return any(token in upper for token in FLAG_TOKENS)


def split_header(header: str) -> tuple[str | None, str, list[str]]:
    """'A-152 · FLOW COMPANIES · CRITICAL' -> ('A-152', 'FLOW COMPANIES', ['CRITICAL'])."""
    action_id: str | None = None
    client_parts: list[str] = []
    flags: list[str] = []

    for raw in header.split("·"):
        segment = raw.strip()
        if not segment:
            continue
        if action_id is None and ACTION_ID_RE.match(segment):
            action_id = segment
            continue
        if _is_flag(segment):
            flags.append(segment)
            continue
        client_parts.append(segment)

    return action_id, " · ".join(client_parts), flags


def split_title(text: str) -> tuple[str, str]:
    """First sentence is the title; the rest is context."""
    text = text.strip()
    if not text:
        return "", ""
    pieces = SENTENCE_SPLIT_RE.split(text, maxsplit=1)
    title = pieces[0].strip()
    rest = pieces[1].strip() if len(pieces) > 1 else ""

    # A stub first sentence ("Fix it.") is not a useful title -- pull one more.
    if len(title) < 20 and rest:
        more = SENTENCE_SPLIT_RE.split(rest, maxsplit=1)
        title = f"{title} {more[0].strip()}".strip()
        rest = more[1].strip() if len(more) > 1 else ""

    if len(title) > TITLE_MAX:
        rest = (title[TITLE_MAX:].strip() + " " + rest).strip()
        title = title[:TITLE_MAX].strip()

    return title.rstrip("."), rest


def parse_content(content: str) -> dict:
    """Pull structure back out of a task content blob."""
    content = (content or "").strip()
    match = HEADER_RE.match(content)
    if match:
        header, body = match.group(1), match.group(2)
        action_id, client, flags = split_header(header)
    else:
        action_id, client, flags = None, "", []
        body = content

    chunks = [c.strip() for c in body.split("|")]
    lead = chunks[0] if chunks else ""
    title, description = split_title(lead)

    fields: dict[str, str] = {}
    extras: list[str] = []
    for chunk in chunks[1:]:
        if not chunk:
            continue
        field_match = FIELD_RE.match(chunk)
        if not field_match:
            extras.append(chunk)
            continue
        key = field_match.group(1).strip().lower()
        value = field_match.group(2).strip()
        if key in KNOWN_FIELDS:
            fields[key] = value
        else:
            extras.append(chunk)

    raid_field = fields.get("raid", "")
    raid_refs = extract_raid_refs(raid_field) or extract_raid_refs(content)

    return {
        "action_id": action_id,
        "client": client,
        "flags": flags,
        "title": title,
        "description": description,
        "owner": fields.get("owner", ""),
        "deliverable": fields.get("deliverable", ""),
        "done_when": fields.get("done when", ""),
        "raid_field": raid_field,
        "raid_refs": raid_refs,
        "extras": extras,
    }


def sanitize_title(title: str) -> str:
    """Keep a composed title inside one sentence so parse(compose(x)) == x.

    A title containing '. ' would be split by the parser on the way back in, so
    the sync would see a change it did not make and write forever.
    """
    text = re.sub(r"\s+", " ", str(title or "")).strip().rstrip(".")
    text = re.sub(r"([.!?])(\s+)", r";\2", text)
    if len(text) > TITLE_MAX:
        text = text[:TITLE_MAX].rstrip()
    return text


def compose_content(item: Item, action_id: str | None = None) -> str:
    """Build task content from a RAID row, in the team's existing shape."""
    header_parts = []
    if action_id or item.action_id:
        header_parts.append(action_id or item.action_id)
    if item.client:
        header_parts.append(item.client.upper())
    header = " · ".join(p for p in header_parts if p)

    title = sanitize_title(item.title)
    lead = title
    description = re.sub(r"\s+", " ", (item.description or "")).strip()
    if description:
        lead = f"{title}. {description}"

    parts = [f"[{header}] {lead}" if header else lead]
    if item.owner:
        parts.append(f"Owner: {item.owner}")
    if item.raid_ref:
        parts.append(f"RAID: {item.raid_ref}")

    return " | ".join(parts)


def attio_task_to_item(task: dict, cfg_status: dict | None = None) -> Item:
    """Normalize a raw Attio task payload into an Item."""
    parsed = parse_content(task.get("content", ""))
    linked = task.get("linked_records") or []
    return Item(
        source="attio",
        key=task["task_id"],
        client=parsed["client"],
        title=parsed["title"],
        description=parsed["description"],
        owner=parsed["owner"],
        due=to_date(task.get("deadline_at")),
        done=bool(task.get("is_completed")),
        attio_id=task["task_id"],
        raid_ref=parsed["raid_refs"][0] if parsed["raid_refs"] else None,
        raid_refs=parsed["raid_refs"],
        action_id=parsed["action_id"],
        raw={
            "task": task,
            "parsed": parsed,
            "linked_record_id": (linked[0] or {}).get("record_id") if linked else None,
        },
    )
