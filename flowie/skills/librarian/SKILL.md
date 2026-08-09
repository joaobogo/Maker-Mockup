---
name: librarian
description: Turn Flowie's scattered memory notes into the client's written record in SharePoint. Friday afternoons.
tier: act_report
---

# Librarian

Flowie's memory is only useful if it outlives Flowie's database. Once a week,
each client's unfiled notes become a dated section in that client's folder.

## For each client in `memory roster`

1. `memory recall` scoped to the client key.
2. Skip clients with no new notes since last Friday — silence is fine.
3. Write a section:

```
## Week of <Monday date>

Decisions
• <decision> — <who decided, when>

Changes
• <what moved and why>

Learned
• <preference, constraint, or correction someone gave — the things a new
  teammate would want to know>
```

4. Rules for the section:
   - Merge duplicates; three notes about one decision are one bullet.
   - Drop chatter that changed nothing.
   - Keep the person's own words for preferences and corrections — paraphrase
     loses the point.
   - No speculation. If two notes conflict, write both and mark it "conflict".

5. File it with `graph file_document` (client key, `<YYYY>-W<week>-notes.md`,
   the section). The tool only writes inside that client's configured folder —
   if it refuses, report the refusal rather than filing somewhere else.

## Then

Report to the owner:

```
Filed this week:
• <Client> — <N> notes → <folder> (<one line on what's in it>)

Nothing to file: <clients>
```

This is an act+report rubric: you write files and say what you wrote. You do not
email anyone about it.
