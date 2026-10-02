# BOT-01 · RAID Updater

**PA + Claude** · every 2h, 08:00–18:00, Mon–Fri, Brasilia

Reads the last two hours of mail, Teams and Attio; extracts commitments;
writes new rows to the RAID workbook; queues the uncertain ones for a
one-word reply from John.

| | |
|---|---|
| Connections | Outlook · Teams · Excel · SharePoint · Office 365 Groups · HTTP |
| Rubric | `/Shared Documents/TaaSFlow-Agents/Rubrics/raid-updater.txt` |
| Model | `claude-sonnet-5` |
| State keys | `raid-updater-cursor`, `-seen-hashes`, `-pending-writes`, `-queue` |

> **Build order.** Steps 1–2 and 5–11 first, with Teams and Attio stubbed to
> empty arrays. Get one clean end-to-end run. Then add step 3 (channels),
> then step 4 (Attio), then the chats half of step 3 last. Step 3's chat
> path is this flow's fiddly 20% and it will eat a morning if you start
> there.

---

## Trigger

**Recurrence**

| Field | Value |
|---|---|
| Interval | 2 |
| Frequency | Hour |
| Time zone | `(UTC-03:00) Brasilia` |
| On these days | Mon Tue Wed Thu Fri |
| At these hours | 8, 10, 12, 14, 16, 18 |
| At these minutes | 0 |

---

## 1 · Get cursor

**SharePoint · Get items**

| Parameter | Value |
|---|---|
| Site Address | `@parameters('taas_SiteUrl')` |
| List Name | `AgentState` |
| Filter Query | `Title eq 'raid-updater-cursor'` |
| Top Count | 1 |

Then **Initialize variable** `Cursor` (String):

```
@{first(body('Get_cursor')?['value'])?['Value']}
```

Guard against a missing row — if `Cursor` is empty the Outlook filter below
returns the entire mailbox. Add a Condition: if `empty(variables('Cursor'))`
then set it to `addHours(utcNow(), -2)`.

Initialize the other three now as well, all String, same pattern:
`SeenHashes` ← `raid-updater-seen-hashes`, `PendingWrites` ←
`raid-updater-pending-writes`, `QueueJson` ← `raid-updater-queue`.

---

## 2 · Pull mail

**Office 365 Outlook · Get emails (V3)** — name it `Get_inbox`

| Parameter | Value |
|---|---|
| Folder | `Inbox` |
| Fetch Only Unread Messages | No |
| Include Attachments | No |
| Search Query | *(blank)* |
| Top | 50 |
| Filter Query | `receivedDateTime ge @{variables('Cursor')}` |

Second copy named `Get_sent`, identical, **Folder = `Sent Items`**.

Sent Items is not decoration. An email where you promise something and the
client's "thanks!" reply are one commitment, and the rubric can only collapse
them if it can see both sides.

**Select** action `Shape_inbox` to trim the payload before it reaches the
model — full bodies will blow past the context you want to pay for:

```
From:    @item()?['from']
Subject: @item()?['subject']
Received:@item()?['receivedDateTime']
Preview: @{substring(item()?['bodyPreview'], 0, min(600, length(item()?['bodyPreview'])))}
```

Repeat as `Shape_sent`.

---

## 3 · Pull Teams

### 3a — Channels (build this first)

For each key channel, **Microsoft Teams · Get messages**:

| Parameter | Value |
|---|---|
| Team | *pick* |
| Channel | *pick* |

The connector has no since-filter, so follow each with a **Filter array**:

```
From:  @body('Get_messages')?['value']
Where: @greater(item()?['createdDateTime'], variables('Cursor'))
```

### 3b — Chats (add after v1 runs clean)

**Office 365 Groups · Send an HTTP request**

```
Method: GET
URI:    https://graph.microsoft.com/v1.0/me/chats?$expand=lastMessagePreview
```

**Filter array** on `body(...)?['value']` where

```
@greater(item()?['lastMessagePreview']?['createdDateTime'], variables('Cursor'))
```

**Apply to each** over the survivors (concurrency 1) → another
**Send an HTTP request**:

```
GET https://graph.microsoft.com/v1.0/me/chats/@{item()?['id']}/messages?$top=20
```

Append the shaped results to an array variable `TeamsMessages`.

Three things about this path:

- Graph throttles. Twenty chats = twenty calls every two hours. Set the
  action's retry policy to Exponential and keep the chat list filtered
  tightly by `lastMessagePreview`.
- `body` comes back as HTML. Strip it with
  `replace(replace(item()?['body']?['content'], '<br>', ' '), '&nbsp;', ' ')`
  or accept tag noise in the bundle — the model handles it, it just costs
  tokens.
- System messages (joins, renames, reactions) come through as messages with
  `messageType` ≠ `message`. Filter them out or the model will earnestly
  try to extract commitments from "Kaio added Fabiana to the chat".

---

## 4 · Pull Attio notes

**HTTP**

```
Method: GET
URI:    https://api.attio.com/v2/notes?limit=50
Headers:
  Authorization: Bearer @{parameters('taas_AttioKey')}
```

Attio's notes endpoint filters awkwardly on query string. Simplest reliable
approach: fetch the most recent 50 and **Filter array** locally:

```
@greater(item()?['created_at'], variables('Cursor'))
```

---

## 5 · Pull current RAID

**Excel Online (Business) · List rows present in a table** × 3 —
`tblWorkplan`, `tblWeeklyRAID`, `tblCRM`.

| Parameter | Value |
|---|---|
| Location / Document Library | *per your workbook* |
| File | `@parameters('taas_WorkbookPath')` |
| Table | `tblWorkplan` |

**Settings → Pagination On, threshold 5000** on each. This is the dedupe
context — a truncated read means duplicate rows, which is the one failure
mode that makes people stop trusting the workbook.

---

## 6 · Compose InputBundle

**Initialize variable** `InputBundle` (Object):

```json
{
  "cursor": "@{variables('Cursor')}",
  "email":  @{take(body('Shape_inbox'), 100)},
  "sent":   @{take(body('Shape_sent'), 100)},
  "teams":  @{take(variables('TeamsMessages'), 100)},
  "attio_notes": @{take(body('Filter_attio'), 100)},
  "raid": {
    "tblWorkplan":   @{body('List_workplan')?['value']},
    "tblWeeklyRAID": @{body('List_weekly')?['value']},
    "tblCRM":        @{body('List_crm')?['value']}
  }
}
```

`take()` on every source. One noisy morning should not produce a 200k-token
request.

---

## 7 · Claude call

Per [F3](00-foundation.md#f3--the-reusable-claude-action), rubric
`/Shared Documents/TaaSFlow-Agents/Rubrics/raid-updater.txt`, model `claude-sonnet-5`.

Truncation guard — **Condition** after the envelope parse:

```
@equals(body('Parse_response')?['stop_reason'], 'end_turn')
```

False branch → AgentLog row, Status `failed`, Summary `truncated: <reason>`,
and terminate. Do not attempt the write path on a truncated response.

**Parse JSON** on `@body('Parse_response')?['content'][0]['text']`:

```json
{
  "type": "object",
  "properties": {
    "add": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "table":    {"type": "string"},
          "client":   {"type": "string"},
          "item":     {"type": "string"},
          "owner":    {"type": "string"},
          "due":      {"type": "string"},
          "priority": {"type": "string"},
          "source":   {"type": "string"}
        },
        "required": ["table", "item"]
      }
    },
    "queue": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "reason":   {"type": "string"},
          "table":    {"type": "string"},
          "client":   {"type": "string"},
          "item":     {"type": "string"},
          "owner":    {"type": "string"},
          "due":      {"type": "string"},
          "priority": {"type": "string"},
          "source":   {"type": "string"}
        }
      }
    }
  }
}
```

Keep `required` to `table` and `item` only. Requiring `owner` or `due` makes
Parse JSON fail on exactly the rows the rubric is designed to emit with
blanks.

**A queue entry is a full row plus a reason**, not just a description. BOT-01b
writes it verbatim when John replies `commit 2` — there is no second model
pass to fill in a field the rubric left empty.

---

## 8 · Write rows

### 8a — Retry pending writes first

Before anything new, **Apply to each** over `json(variables('PendingWrites'))`
(concurrency 1) → Excel **Add a row into a table**. Rows that failed on a
423 lock last run go in before this run's rows, so the workbook stays in
commitment order. Clear `raid-updater-pending-writes` to `[]` after the loop
succeeds.

### 8b — Condition

```
@greater(length(body('Parse_add')?['add']), 0)
```

### 8c — Apply to each `add` — **concurrency 1**

**Compose** `Hash`:

```
@{toLower(concat(item()?['client'], '|', item()?['item']))}
```

**Condition** — dedupe guard:

```
@not(contains(variables('SeenHashes'), outputs('Hash')))
```

True branch:

**Excel · Add a row into a table** — table from `item()?['table']`. The
connector needs a literal table name, so use a **Switch** on
`item()?['table']` with one Add-a-row action per table rather than trying to
pass it dynamically.

Row mapping:

| Column | Value |
|---|---|
| RowID | `@{guid()}` |
| Client | `@{item()?['client']}` |
| Item | `@{item()?['item']}` |
| Owner | `@{item()?['owner']}` |
| Due | `@{item()?['due']}` |
| Priority | `@{item()?['priority']}` |
| Status | `Open` |
| Source | `@{item()?['source']}` |
| AddedBy | `raid-updater` |
| AddedAt | `@{utcNow()}` |

Then **Append to string variable** `SeenHashes` ← `outputs('Hash')`.

**Configure run after** on a `Catch_write` scope → *has failed* → append the
current `item()` to a `PendingWrites` array variable instead of failing the
run. This is the 423-lock survival path; without it one locked workbook
loses a whole run's extraction.

After the loop: **SharePoint Update item** on `raid-updater-seen-hashes` and
`raid-updater-pending-writes`.

> Trim `SeenHashes` periodically. It grows forever and every run reads it
> into memory. Keeping the last ~500 hashes is plenty — anything older is
> already visible in the workbook itself, which the rubric also reads.

---

## 9 · Digest

**Teams · Post message in a chat with Flow bot** → `@parameters('taas_JohnUpn')`:

```
RAID Updater · @{convertFromUtc(utcNow(),'E. South America Standard Time','HH:mm')}

Added @{length(body('Parse_add')?['add'])}:
@{join(select(body('Parse_add')?['add'], concat('• ', item()?['client'], ' — ', item()?['item'])), '
')}

Needs you:
@{join(range(0, length(body('Parse_add')?['queue'])), '')}
```

For the numbered queue, build it with a **Select** over the queue array
using `item()` and an incrementing counter, or simplest: an `Apply to each`
appending `concat(iterationIndexes... )`. The practical version is a
**Select** with

```
@concat(string(add(indexOf(body('Parse_add')?['queue'], item()), 1)), '. ',
        item()?['item'], '  (', item()?['reason'], ')')
```

then `join(...)` with a newline.

End the message with: `reply: commit 1,3`

Write the queue array to `raid-updater-queue` in AgentState so BOT-01b can
find it.

---

## 10 · Cursor + log

**SharePoint · Update item** on `raid-updater-cursor` → `Value = @{utcNow()}`.

Update it **only on the success path**. A failed run that advances the
cursor loses two hours of communication permanently, and nobody notices
until a commitment goes missing.

**SharePoint · Create item** in `AgentLog`: Bot `BOT-01`, RunAt `utcNow()`,
Status `ok`, Summary `added N, queued M`.

---

## BOT-01b · Commit

Separate flow, deliberately tiny. **In the solution package.**

**Trigger — Manually trigger a flow**, one text input: `Items to commit
(e.g. 1,3)`. It appears as a button in the Power Automate mobile app, right
next to BOT-06b Accept.

> **This deviates from the build book**, which describes replying `commit
> 1,3` in the Flow bot thread. That reads better, but Teams' *When a new chat
> message is added* trigger does not reliably fire on replies in the Flow bot
> conversation — and a commit flow that silently never runs loses the queued
> items with no error anywhere, which is the worst available failure mode.
> The button works from the same phone in the same moment with no chat-id
> plumbing.
>
> If you confirm the chat trigger fires in your tenant, swap it in: add a
> Condition on `@startsWith(toLower(trim(triggerBody()?['body']?['content'])),
> 'commit')` and point `Indices` at the message text instead of
> `triggerBody()?['text']`. Nothing below the trigger changes.

1. **Init** `CommittedIdx` (array) and `Committed` (array).
2. **SharePoint Get items** → `raid-updater-queue`.
3. **Compose** `Queue`:
   `@json(coalesce(first(body('Get_queue')?['value'])?['Value'], '[]'))`
4. **Compose** `Indices` — tolerates `commit 1,3`, `1, 3` and `2`:
   ```
   @split(replace(replace(toLower(trim(coalesce(triggerBody()?['text'], ''))), 'commit', ''), ' ', ''), ',')
   ```
5. **Apply to each** index (concurrency 1):
   - **Compose** `Idx` = `@{sub(int(trim(items('For_each_index'))), 1)}`
   - **Condition** — `Idx >= 0` and `Idx < length(Queue)`. `commit 9` against
     a 3-item queue must not fail the flow.
   - **Compose** `Row` = `@outputs('Queue')[int(outputs('Idx'))]`
   - **Switch** on `Row.table` → Excel **Add a row into a table**,
     `AddedBy = raid-updater-commit`. An entry with a blank `table` hits the
     default branch and stays in the queue rather than landing in the wrong
     one.
   - Append `Idx` to `CommittedIdx`, `Row.item` to `Committed`.
6. **Rebuild the remainder.** Filter array cannot see an index, so filter
   over `range()` and map back:
   ```
   Filter_remaining_idx:  from @range(0, length(outputs('Queue')))
                          where @not(contains(variables('CommittedIdx'), item()))
   Build_remaining:       from @body('Filter_remaining_idx')
                          select @outputs('Queue')[item()]
   ```
7. **SharePoint Update item** → `raid-updater-queue` = the remainder. This is
   what stops a second `commit 1` double-writing the same item.
8. Teams confirmation + AgentLog row.

---

## Failure modes

**Excel 423 lock.** Covered by 8a/8c above. Most common cause is the
workbook being open in desktop Excel. Keep it closed, or keep it in the
browser.

**Cursor drift.** If a run fails after step 8 but before step 10, the next
run re-reads the same window. The hash dedupe absorbs it — that is what
`seen-hashes` is for, not just intra-run duplicates.

**Over-extraction.** If the digest is consistently long, the rubric is too
loose, not the flow. Edit `raid-updater.txt`, tighten the "what counts"
section, and never touch the flow.
