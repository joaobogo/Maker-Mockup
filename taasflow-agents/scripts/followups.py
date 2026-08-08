#!/usr/bin/env python3
"""CRM follow-up engine — every decision that does not need judgement.

The split is deliberate: this file decides *who* is due and *who* to skip for
reasons that are computable (cadence, terminal stage, already drafted today).
The agent decides only the two things that need reading a thread — did they
already reply, is a meeting being arranged — and the prose itself.

Keeping it this way means the expensive part (the model) never re-derives date
maths, and the cheap part (this file) is unit-testable offline.

Commands:
  due        list contacts due today, plus offline skips, as JSON
  record     write back after a draft was created, or log a skip
  summary    build the owner DM line for a given day
  lint       check draft text against the banned-phrase / length rules
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from crm_source import (  # noqa: E402
    ROW_INDEX,
    build_source,
    format_date,
    load_config,
    parse_date,
)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(BASE_DIR, "config")
STATE_PATH = os.path.join(BASE_DIR, "state", "runs.jsonl")

# Skip reasons this file can decide on its own. The agent supplies the rest.
SKIP_TERMINAL_STAGE = "stage is terminal"
SKIP_TOO_SOON = "last touched {days} business day(s) ago (min {minimum})"
SKIP_ALREADY_DRAFTED = "already drafted today"
SKIP_NO_EMAIL = "no email address on the RAID row"
SKIP_HELD = "held by Notes until {date}"


# --------------------------------------------------------------------------
# business-day arithmetic
# --------------------------------------------------------------------------

def is_business_day(day: dt.date) -> bool:
    return day.weekday() < 5


def add_business_days(start: dt.date, count: int) -> dt.date:
    """Advance `count` business days from `start` (weekends skipped)."""
    if count <= 0:
        return start
    day = start
    remaining = count
    while remaining > 0:
        day += dt.timedelta(days=1)
        if is_business_day(day):
            remaining -= 1
    return day


def business_days_between(earlier: dt.date, later: dt.date) -> int:
    """Count business days strictly after `earlier` up to and including `later`."""
    if later <= earlier:
        return 0
    days = 0
    day = earlier
    while day < later:
        day += dt.timedelta(days=1)
        if is_business_day(day):
            days += 1
    return days


# --------------------------------------------------------------------------
# Notes directives — the documented escape hatch from stage defaults
# --------------------------------------------------------------------------

_CADENCE_RE = re.compile(r"\bcadence\s*[:=]\s*(\d+)\s*d\b", re.IGNORECASE)
_HOLD_RE = re.compile(r"\bhold\s*[:=]\s*(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)


def notes_cadence_override(notes: str | None) -> int | None:
    match = _CADENCE_RE.search(notes or "")
    return int(match.group(1)) if match else None


def notes_hold_until(notes: str | None) -> dt.date | None:
    match = _HOLD_RE.search(notes or "")
    return parse_date(match.group(1)) if match else None


def cadence_for(stage: str | None, notes: str | None, stages_config: dict) -> int:
    override = notes_cadence_override(notes)
    if override is not None:
        return override
    table = stages_config.get("cadence_business_days", {})
    key = (stage or "").strip().lower()
    if key in table:
        return int(table[key])
    return int(stages_config.get("default_cadence_business_days", 3))


def is_terminal(stage: str | None, stages_config: dict) -> bool:
    key = (stage or "").strip().lower()
    terminal = {s.lower() for s in stages_config.get("terminal_stages", [])}
    return key in terminal


# --------------------------------------------------------------------------
# state log — gives idempotency and feeds the summary
# --------------------------------------------------------------------------

def read_state() -> list[dict]:
    if not os.path.exists(STATE_PATH):
        return []
    entries = []
    with open(STATE_PATH, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # a torn line must never take down the run
    return entries


def append_state(entry: dict) -> None:
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def drafted_today(email: str, today: dt.date, state: list[dict]) -> bool:
    target = (email or "").strip().lower()
    return any(
        entry.get("action") == "drafted"
        and entry.get("date") == format_date(today)
        and (entry.get("email") or "").strip().lower() == target
        for entry in state
    )


# --------------------------------------------------------------------------
# the due/skip decision
# --------------------------------------------------------------------------

def evaluate(rows: list[dict], config: dict, today: dt.date, state: list[dict]) -> dict:
    columns = config["crm"]["columns"]
    stages_config = config["stages"]
    minimum = int(stages_config.get("min_business_days_between_touches", 3))

    due, skipped = [], []

    for row in rows:
        contact = (row.get(columns["contact"]) or "").strip()
        email = (row.get(columns["email"]) or "").strip()
        stage = (row.get(columns["stage"]) or "").strip()
        notes = (row.get(columns["notes"]) or "").strip()
        next_touch = parse_date(row.get(columns["next_touch"]))
        last_touch = parse_date(row.get(columns["last_touch"]))

        if not contact and not email:
            continue  # blank spacer row

        item = {
            "row_index": row.get(ROW_INDEX),
            "contact": contact,
            "company": (row.get(columns["company"]) or "").strip(),
            "email": email,
            "stage": stage,
            "owner": (row.get(columns["owner"]) or "").strip()
            or config["crm"]["owner"]["default"],
            "notes": notes,
            "next_touch": format_date(next_touch) if next_touch else None,
            "last_touch": format_date(last_touch) if last_touch else None,
        }

        if is_terminal(stage, stages_config):
            continue  # not due and not worth reporting as a skip

        if next_touch is None or next_touch > today:
            continue  # simply not due yet

        hold = notes_hold_until(notes)
        if hold and hold > today:
            skipped.append({**item, "reason": SKIP_HELD.format(date=format_date(hold))})
            continue

        if not email:
            skipped.append({**item, "reason": SKIP_NO_EMAIL})
            continue

        if drafted_today(email, today, state):
            skipped.append({**item, "reason": SKIP_ALREADY_DRAFTED})
            continue

        if last_touch is not None:
            elapsed = business_days_between(last_touch, today)
            if elapsed < minimum:
                skipped.append(
                    {**item, "reason": SKIP_TOO_SOON.format(days=elapsed, minimum=minimum)}
                )
                continue

        item["cadence_business_days"] = cadence_for(stage, notes, stages_config)
        item["next_touch_if_drafted"] = format_date(
            add_business_days(today, item["cadence_business_days"])
        )
        due.append(item)

    return {
        "date": format_date(today),
        "due_count": len(due),
        "skipped_count": len(skipped),
        "due": due,
        "skipped": skipped,
    }


# --------------------------------------------------------------------------
# draft linting — the rules from SKILL.md, enforced in code not vibes
# --------------------------------------------------------------------------

def count_sentences(text: str) -> int:
    stripped = re.sub(r"\s+", " ", (text or "").strip())
    if not stripped:
        return 0
    # Protect common abbreviations so they do not read as sentence ends.
    for abbrev in ("e.g.", "i.e.", "Mr.", "Ms.", "Mrs.", "Dr.", "vs.", "etc."):
        stripped = stripped.replace(abbrev, abbrev.replace(".", "․"))
    parts = [p for p in re.split(r"[.!?]+(?:\s|$)", stripped) if p.strip()]
    return len(parts)


def lint_draft(text: str, stages_config: dict) -> dict:
    problems = []
    lowered = (text or "").lower()

    for phrase in stages_config.get("banned_phrases", []):
        if phrase.lower() in lowered:
            problems.append(f"banned phrase: {phrase!r}")

    max_sentences = int(stages_config.get("max_sentences", 3))
    sentences = count_sentences(text)
    if sentences > max_sentences:
        problems.append(f"{sentences} sentences (max {max_sentences})")
    if sentences == 0:
        problems.append("empty draft")

    if "?" not in (text or ""):
        problems.append("no question mark — a follow-up needs one concrete ask")

    return {"ok": not problems, "sentences": sentences, "problems": problems}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _today(value: str | None) -> dt.date:
    if value:
        parsed = parse_date(value)
        if not parsed:
            raise SystemExit(f"unparseable --today: {value!r}")
        return parsed
    return dt.date.today()


def cmd_due(args) -> int:
    config = load_config(CONFIG_DIR)
    source = build_source(config["crm"], BASE_DIR)
    result = evaluate(source.read_rows(), config, _today(args.today), read_state())
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def cmd_record(args) -> int:
    config = load_config(CONFIG_DIR)
    columns = config["crm"]["columns"]
    today = _today(args.today)

    entry = {
        "date": format_date(today),
        "email": args.email,
        "contact": args.contact or "",
        "action": "drafted" if args.drafted else "skipped",
        "reason": args.reason or "",
        "draft_id": args.draft_id or "",
    }

    if args.drafted:
        if args.row_index is None:
            raise SystemExit("--row-index is required with --drafted")

        # The draft already exists in Outlook by the time we get here, so the
        # state entry is written whatever happens below. If the CRM write-back
        # fails and we skipped logging, tomorrow's run would draft the same
        # person again — a duplicate is worse than a stale NextTouch.
        entry["writeback_ok"] = False
        try:
            source = build_source(config["crm"], BASE_DIR)
            rows = source.read_rows()
            row = next((r for r in rows if r.get(ROW_INDEX) == args.row_index), None)
            if row is None:
                raise KeyError(f"row {args.row_index} not found in CRM")

            cadence = cadence_for(
                row.get(columns["stage"]), row.get(columns["notes"]), config["stages"]
            )
            next_touch = add_business_days(today, cadence)
            # LastTouch moves only when a draft actually exists — that is what
            # keeps a failed run from pushing the whole pipeline to the right.
            source.update_row(
                args.row_index,
                {
                    columns["last_touch"]: format_date(today),
                    columns["next_touch"]: format_date(next_touch),
                },
            )
            entry["writeback_ok"] = True
            entry["next_touch"] = format_date(next_touch)
            entry["cadence_business_days"] = cadence
        except Exception as exc:  # noqa: BLE001 — the draft must still be recorded
            entry["writeback_error"] = f"{type(exc).__name__}: {exc}"

    append_state(entry)
    print(json.dumps(entry, ensure_ascii=False))
    # Non-zero tells the caller to surface the failure in the summary while the
    # draft itself, and the record of it, both stand.
    return 0 if entry.get("writeback_ok", True) else 1


def cmd_summary(args) -> int:
    today = _today(args.today)
    stamp = format_date(today)
    entries = [e for e in read_state() if e.get("date") == stamp]
    drafted = [e for e in entries if e.get("action") == "drafted"]
    skipped = [e for e in entries if e.get("action") == "skipped"]

    names = ", ".join(e.get("contact") or e.get("email", "?") for e in drafted) or "none"
    skips = "; ".join(
        f"{e.get('contact') or e.get('email', '?')} — {e.get('reason', 'no reason given')}"
        for e in skipped
    )

    line = f"{len(drafted)} follow-ups drafted: {names}."
    if skipped:
        line += f" Skipped {len(skipped)}: {skips}."

    # A silent write-back failure is how duplicate drafts start, so it goes in
    # the summary a human actually reads rather than only in the log.
    stalled = [e for e in drafted if e.get("writeback_ok") is False]
    if stalled:
        who = ", ".join(e.get("contact") or e.get("email", "?") for e in stalled)
        line += f" RAID write-back failed for {len(stalled)}: {who} — check before the next run."

    print(line)
    return 0


def cmd_lint(args) -> int:
    config = load_config(CONFIG_DIR)
    text = args.text if args.text is not None else sys.stdin.read()
    result = lint_draft(text, config["stages"])
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CRM follow-up engine")
    subs = parser.add_subparsers(dest="command", required=True)

    due = subs.add_parser("due", help="list contacts due today plus offline skips")
    due.add_argument("--today", help="override today's date (YYYY-MM-DD), for testing")
    due.set_defaults(func=cmd_due)

    record = subs.add_parser("record", help="write back a draft, or log a skip")
    record.add_argument("--email", required=True)
    record.add_argument("--contact")
    record.add_argument("--row-index", type=int)
    record.add_argument("--draft-id")
    record.add_argument("--reason")
    record.add_argument("--today")
    outcome = record.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--drafted", action="store_true")
    outcome.add_argument("--skipped", action="store_true")
    record.set_defaults(func=cmd_record)

    summary = subs.add_parser("summary", help="build the owner DM line")
    summary.add_argument("--today")
    summary.set_defaults(func=cmd_summary)

    lint = subs.add_parser("lint", help="check draft text against the rules")
    lint.add_argument("--text", help="draft body; omit to read stdin")
    lint.set_defaults(func=cmd_lint)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
