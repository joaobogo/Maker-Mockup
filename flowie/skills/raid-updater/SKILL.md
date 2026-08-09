---
name: raid-updater
description: Keep the RAID matching reality — fold new commitments and status changes from Teams and mail into the workbook.
tier: act_report
---

# RAID updater

Runs at 08, 10, 12, 14, 16 and 18 on weekdays. The job is narrow on purpose:
the workbook should say what is actually true, and nothing else should change.

## Look

1. `memory recall` for scope `raid-updater` — the cursor line from your last run
   tells you how far you got ("scanned to 2026-08-08T14:00Z").
2. `graph search_chats` for commitments made since then: phrases like "vou",
   "I'll", "até", "by Friday", "deadline", "entrego", "ficou comigo".
3. `graph search_mail` for client replies that change a date or a scope.
4. `raid read_rows` on `tblWorkplan` and `tblWeeklyRAID` so you know what
   already exists.

## Change only these things

- **A new commitment with an owner and a date that has no row** → `raid add_row`
  on `tblWorkplan` (Item, Client, Owner, Due, Status=Open, Source=<link or
  channel>).
- **A row whose date visibly moved** → `raid update_row` with the new Due and a
  Note saying who moved it and where they said so.
- **A row someone said is finished** → `raid update_row` Status=Done. Never
  delete.

Do not touch anything else. Do not tidy, reword, reprioritise, or fix
capitalisation. Ambiguity is a reason to leave it alone and mention it.

## Then

Write a cursor note with `memory remember` (scope `raid-updater`): what you
scanned up to.

## Output

If you changed nothing, output exactly `NOTHING` — the scheduler stays quiet.

Otherwise:

```
RAID updated:
• added — <item> (<client>, owner <who>, due <date>) — from <where they said it>
• moved — <item> <old date> → <new date> — <who> said so in <where>
• closed — <item> — <who> said it's done

Unsure, left alone:
• <thing> — <why it's ambiguous>
```

Every line must trace to something a person actually wrote. If you cannot point
at the message, it does not go in the workbook.
