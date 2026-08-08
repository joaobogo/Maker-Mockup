# Cursors and the shared dedupe hash list

## AgentState

One SharePoint list, `AgentState`. Two columns that matter: `Title` (the key)
and `Value` (multi-line text). Every flow that reads a time window keeps its
place here.

### Read the cursor

1. **SharePoint — Get items**, list `AgentState`
   Filter Query: `Title eq 'meeting-tasks-cursor'`
   Top count: 1
2. **Compose `cursor`**:
   ```
   @{if(empty(body('Get_cursor')?['value']), addDays(utcNow(),-1), first(body('Get_cursor')?['value'])?['Value'])}
   ```
   The `empty` branch is the cold-start default. Pick a short window (−1 day),
   never `-30d` — a first run that pulls a month of mail through Claude is an
   expensive way to learn this lesson.

### Advance the cursor

At the **end of TRY**, never in FINALLY (see `02-try-catch.md`):

- **SharePoint — Update item**, `AgentState`, id from step 1,
  `Value` = `@{variables('runStartedUtc')}`

Capture `runStartedUtc` as `utcNow()` in the **first** action of TRY, not at the
end. Using end-of-run time silently drops anything that arrived while the flow
was executing.

### Cursor keys in Book 2

| Key | Owner | Default window |
|---|---|---|
| `meeting-tasks-cursor` | Bot 7 | −1 day |
| `request-detector-cursor` | Bot 8 | −2 hours |
| `seen-hashes` | Bots 1 + 8 (shared) | — |
| `triage-mute` | Bot 9 | — |
| `brief-extras` | Bot 14 → read by Bot 2 | — |
| `prep-done:<eventId>` | Bot 11a | — |

## The shared `seen-hashes` list

Bot 1 (2-hour sweep) and Bot 8 (30-minute fast lane) read the same sources. Both
read and write **one** AgentState key, `seen-hashes`, so the slow sweep never
re-adds what the fast lane already caught.

### Hash function

```
@{substring(replace(base64(concat(toLower(trim(item()?['from'])), '|', toLower(trim(item()?['subject'])), '|', item()?['sent'])), '=', ''), 0, 22)}
```

Deliberately built from **sender + subject + sent timestamp** — stable across
both bots, and immune to body edits and signature churn.

### Check before processing

- **Compose `seenList`**: `@{split(outputs('Get_seen_hashes'), ',')}`
- **Condition**: `@{contains(outputs('seenList'), outputs('itemHash'))}` is
  equal to `false` → process. Otherwise skip.

### Write after processing

Append the new hashes, then **trim to the newest 500** so the list does not grow
without bound (SharePoint multi-line text caps out and the flow starts failing on
a Tuesday for no visible reason):

```
@{join(take(reverse(union(variables('newHashes'), outputs('seenList'))), 500), ',')}
```

Write it **once**, at the end of TRY, from a collected array variable — not once
per item inside the loop. Per-item writes to the same list item race each other
and lose hashes.

## Rubric split between Bot 1 and Bot 8

Building both means one sentence changes in each rubric file:

- **`request-detector.txt` (Bot 8)** — owns DELIVERABLE detection from chat and
  mail. Already written that way.
- **Bot 1's rubric (Book 1)** — drop deliverable/request detection, keep risks,
  decisions, and CRM signals. Add: *"Client requests and deliverables are handled
  by the request detector — do not output them here."*

Without that edit both bots log the same request, the hash list stops them from
double-writing, and you spend an afternoon wondering why Bot 1's output looks
empty.
