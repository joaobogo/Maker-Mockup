#!/usr/bin/env python3
"""Turn brief-input.json into the user message for the model.

Two jobs: trim the input so a busy day still fits in one cheap call, and
pre-compute the arithmetic (ages, overdue counts, reply gaps) that a model
should never be doing by hand.

    build_prompt.py /tmp/brief-input.json  > prompt.txt
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone

BRT = timezone(timedelta(hours=-3))

CAPS = {"mail": 45, "teams": 60, "slack": 40, "attio": 40, "calendar": 25}
RAID_ROWS = 120
TEXT_CHARS = 420


def parse(ts):
    if not ts:
        return None
    ts = str(ts).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def brt(ts):
    d = parse(ts)
    return d.astimezone(BRT).strftime("%d %b %H:%M") if d else ""


def hours_since(ts, now):
    d = parse(ts)
    return round((now - d).total_seconds() / 3600, 1) if d else None


def business_hours_since(ts, now):
    """Rough BRT business-hour age: 09:00-18:00 Mon-Fri. Used for the
    '>4 business hours unanswered' rule, which is nonsense in wall time."""
    d = parse(ts)
    if not d:
        return None
    cur, end, total = d.astimezone(BRT), now.astimezone(BRT), 0.0
    if cur > end:
        return 0.0
    while cur < end:
        nxt = min(cur + timedelta(minutes=30), end)
        if cur.weekday() < 5 and 9 <= cur.hour < 18:
            total += (nxt - cur).total_seconds() / 3600
        cur = nxt
    return round(total, 1)


def trim(text, n=TEXT_CHARS):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/brief-input.json"
    with open(path) as fh:
        data = json.load(fh)

    now = parse(data.get("window", {}).get("end_utc")) or datetime.now(timezone.utc)
    src = data.get("sources", {})
    dropped = []

    def items(name):
        raw = (src.get(name) or {}).get("items") or []
        cap = CAPS.get(name, 40)
        if len(raw) > cap:
            dropped.append(f"{name}: showing {cap} of {len(raw)}")
            raw = raw[:cap]
        return raw

    # --- comms ------------------------------------------------------------
    my_domains = {d.lower() for d in data.get("people", {}).get("_our_domains", [])} or set()
    if not my_domains:
        my_domains = {
            (p.get("email") or "").split("@")[-1].lower()
            for p in data.get("people", {}).values()
            if isinstance(p, dict) and p.get("email")
        }
        my_domains.discard("")

    mail = []
    threads_we_touched = set()
    for m in items("mail"):
        sender = (m.get("from") or "").lower()
        if sender.split("@")[-1] in my_domains:
            threads_we_touched.add(m.get("thread"))
    for m in items("mail"):
        sender = (m.get("from") or "").lower()
        external = sender.split("@")[-1] not in my_domains
        mail.append(
            {
                "from": m.get("from_name") or m.get("from"),
                "addr": m.get("from"),
                "external": external,
                "subject": trim(m.get("subject"), 140),
                "at_brt": brt(m.get("received")),
                "age_h": hours_since(m.get("received"), now),
                "age_business_h": business_hours_since(m.get("received"), now)
                if external
                else None,
                "unread": m.get("unread"),
                "flagged": m.get("flagged"),
                "we_replied_in_thread": m.get("thread") in threads_we_touched,
                "preview": trim(m.get("preview")),
            }
        )

    teams = [
        {
            "from": t.get("from"),
            "at_brt": brt(t.get("created")),
            "age_h": hours_since(t.get("created"), now),
            "mentions": t.get("mentions") or [],
            "text": trim(t.get("text")),
        }
        for t in items("teams")
    ]

    slack = [
        {
            "channel": s.get("channel"),
            "from": s.get("user"),
            "at_brt": brt(s.get("at")),
            "age_h": hours_since(s.get("at"), now),
            "mentions_me": s.get("mentions_me", False),
            "text": trim(s.get("text")),
        }
        for s in items("slack")
    ]

    calendar = [
        {
            "subject": trim(c.get("subject"), 120),
            "start_brt": brt(c.get("start_utc")),
            "end_brt": brt(c.get("end_utc")),
            "attendees": [a.get("name") or a.get("email") for a in (c.get("attendees") or [])][:8],
            "declined": [
                a.get("name") or a.get("email")
                for a in (c.get("attendees") or [])
                if a.get("response") == "declined"
            ],
            "unanswered": [
                a.get("name") or a.get("email")
                for a in (c.get("attendees") or [])
                if a.get("response") in ("none", "notResponded")
            ][:6],
            "location": c.get("location") or ("online" if c.get("online") else ""),
            "preview": trim(c.get("preview"), 200),
        }
        for c in items("calendar")
    ]

    # --- tasks ------------------------------------------------------------
    tasks, overdue_by_owner = [], {}
    for t in items("attio"):
        owners = t.get("assignees") or ["unassigned"]
        tasks.append(
            {
                "task": trim(t.get("content"), 200),
                "due_brt": brt(t.get("deadline")),
                "overdue": t.get("overdue"),
                "hours_to_due": -(hours_since(t.get("deadline"), now) or 0),
                "owners": owners,
                "client": (t.get("linked_names") or [""])[0],
            }
        )
        if t.get("overdue"):
            for o in owners:
                rec = overdue_by_owner.setdefault(o, {"count": 0, "oldest": None, "oldest_task": ""})
                rec["count"] += 1
                age = hours_since(t.get("deadline"), now) or 0
                if rec["oldest"] is None or age > rec["oldest"]:
                    rec["oldest"] = age
                    rec["oldest_task"] = trim(t.get("content"), 90)

    # --- the plan ---------------------------------------------------------
    raid_src = src.get("raid") or {}
    raid = {}
    for name, tbl in (raid_src.get("tables") or {}).items():
        recs = tbl.get("records") or []
        if len(recs) > RAID_ROWS:
            dropped.append(f"raid/{name}: showing {RAID_ROWS} of {len(recs)}")
            recs = recs[:RAID_ROWS]
        raid[name] = {
            "ok": tbl.get("ok", False),
            "rows": tbl.get("rows", len(recs)),
            "records": [
                {k: trim(v, 200) for k, v in r.items()} for r in recs if isinstance(r, dict)
            ],
        }

    payload = {
        "now_brt": data.get("generated_at_brt"),
        "window": data.get("window"),
        "clients": data.get("clients"),
        "team": sorted(
            {o for t in tasks for o in t["owners"] if o and o != "unassigned"}
        ),
        "plan_raid": raid,
        "tasks_due_or_overdue": tasks,
        "overdue_by_owner": overdue_by_owner,
        "today_calendar": calendar,
        "comms": {"mail": mail, "teams": teams, "slack": slack},
        "warnings": (data.get("warnings") or []) + dropped,
        "counts": data.get("counts"),
    }

    print(
        "Here is today's input. Everything you write must trace to a field in "
        "this document.\n\nNotes on the data:\n"
        "- age_h is wall-clock hours; age_business_h counts only 09:00-18:00 "
        "BRT Mon-Fri and is what the >4 business hours rule means.\n"
        "- we_replied_in_thread=false on an external message means nothing from "
        "our side appeared in that thread inside the window.\n"
        "- hours_to_due is negative when a task is already overdue.\n"
        "- overdue_by_owner is pre-counted; use it verbatim for the TEAM line.\n"
        "- warnings describe data gaps, not events.\n\n```json\n"
        + json.dumps(payload, ensure_ascii=False, indent=1, default=str)
        + "\n```\n\nWrite the brief now. Skeleton and caps exactly as specified."
    )


if __name__ == "__main__":
    main()
