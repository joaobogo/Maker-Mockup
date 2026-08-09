---
name: command-center
description: The morning brief — what matters today, pulled from the RAID, the calendar, the mailbox and the CRM.
tier: read
---

# Morning brief

Runs at 07:30 on weekdays, and any time someone asks for "the brief".

## Gather (in this order, and do not skip a source silently)

1. `raid overdue` — everything past due.
2. `raid read_rows` on `tblWeeklyRAID` filtered to `Status: Open` — risks and
   issues live right now.
3. `raid read_rows` on `tblWorkplan` — items due in the next 3 days.
4. `graph calendar_view` for today, 06:00 → 22:00 local.
5. `graph search_mail` for anything unanswered from a client domain in the last
   36 hours (use the client list from `memory roster`).
6. `attio list_tasks` — CRM tasks with a deadline today or overdue.
7. `propose pending` (all: true) — drafts still waiting on a 👍.

If a source fails, say so in one line under "Couldn't reach" and carry on. Never
fill a gap with a guess.

## Write it like this

```
Bom dia. <one sentence: the shape of the day>

🔴 Late
• <item> — <client>, <N> days late, owner <who>

📅 Today
• 09:00 <meeting> — <who>. <one clause of what it's for>

⚠️ Watch
• <risk or unanswered client mail — why it matters today>

✅ Waiting on you
• <proposal or approval> — 👍 to release

Nothing else needs you today.
```

Rules:

- Under ten bullets total. If there are more, keep the ones with a deadline or a
  client on the other end and say "+N more in the RAID".
- Never pad. If a section is empty, delete the heading. If the whole day is
  quiet, say so in one line — that is a useful brief.
- Portuguese, since this goes to John. Keep client names and RAID terms as they
  are written in the workbook.
- No preamble, no sign-off, no "let me know if you need anything".
- This is a READ rubric. Do not write to the RAID from it, even if something is
  obviously wrong — mention it under Watch instead.
