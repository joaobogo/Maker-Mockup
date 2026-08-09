---
name: meeting-prep
description: Everything you need five minutes before a call — history, open items, and the two questions that decide the meeting.
tier: read
---

# Meeting prep

Input: a client name, a meeting subject, or nothing (then take the next meeting
on today's calendar).

## Gather

1. `graph calendar_view` — find the meeting: when, who's coming, the invite body.
2. `memory roster` → resolve the client, its channel, domains and owner.
3. `attio find_record` then `attio call_notes` — what the CRM says happened last.
4. `graph search_mail` — the last thread with that domain (read it with
   `read_thread`, don't work from previews).
5. `raid read_rows` — open items for this client in `tblWorkplan` and
   `tblWeeklyRAID`.
6. `memory recall` scoped to the client — what you learned in past threads.

## Output

```
<Client> — <meeting> · <time>
Attendees: <names, and their role if you know it>

Where we left it
• <last real exchange: what they asked, what we promised, when>

Open with us
• <item> — due <date>, owner <who>, status <status>

Open with them
• <what we're waiting on from them, and how long it's been>

Ask them
1. <question that unblocks something concrete>
2. <question that surfaces the risk you can see in the RAID>

Watch out
• <the thing that will make this call awkward, said plainly>
```

Rules:

- Facts with dates, not impressions. Every bullet traces to a note, a mail or a
  RAID row.
- If the last contact was more than three weeks ago, say so on its own line —
  that changes how the call should open.
- Empty sections get deleted, not filled.
- Read-only rubric: no rows, no tasks, no drafts. If prep reveals something that
  should be in the RAID, end with one line: "worth adding: …".
