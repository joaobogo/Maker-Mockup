# BOT-05 · RAID ⇄ Attio Sync

**PA + Claude** · daily 23:00, Brasilia · **build in week 2**

Reconciles the RAID workbook with Attio. Deterministic pass first; the model
only sees what could not be matched on ID.

| | |
|---|---|
| Connections | Excel · SharePoint · Teams · HTTP |
| Rubric | `/Shared Documents/TaaSFlow-Agents/Rubrics/raid-attio-sync.txt` |
| Model | `claude-sonnet-5` |

> **Week 2, not week 1.** This is the only bot in Part 1 that writes to two
> systems, and the only one where a bad write is hard to undo. Get Bots 1–4
> running and trusted first.

---

## Before the first run

**Add an `AttioID` column** to `tblWorkplan` and `tblCRM`. Leave it blank —
the sync populates it. Without this column there is nothing to match on and
every row goes to the model as unmatched.

**Point `taas_WorkbookPath` at a COPY of the workbook for the first three
nights.** That is what the environment variable is for: one field to change,
one field to change back. Read the tblSyncLog each morning, satisfy yourself
the conflict rules do what you expect, then swap the path to the real
workbook.

Three nights is not superstition. Night one shows you the initial matching
burst, night two shows you steady state, night three shows you whether
anything oscillates.

---

## Trigger

**Recurrence** — 1 Day, timezone `(UTC-03:00) Brasilia`, hour 23, minute 0.

23:00 is after everyone has stopped editing and before the next morning's
Bot 1 run. Do not move it into working hours — the workbook will be open in
someone's Excel and every write will 423.

---

## 1 · Read both sides

**Excel · List rows present in a table** → `tblWorkplan` and `tblCRM`,
pagination on. Include the `AttioID` column.

**HTTP** → Attio tasks modified in the last 24h:

```
GET https://api.attio.com/v2/tasks?limit=100
Authorization: Bearer @{parameters('taas_AttioKey')}
```

**Filter array** on `@greater(item()?['updated_at'], variables('Cursor'))`,
cursor from AgentState key `attio-sync-cursor`.

---

## 2 · Deterministic pass

Everything with an `AttioID` on both sides is handled here. No model.

**Filter array** `Matched_raid` — rows where `AttioID` is not empty.

**Apply to each** matched row (concurrency 1):

- **Filter array** the Attio results for `id eq item()?['AttioID']` → the
  counterpart. If empty, this row's Attio task was not modified today;
  skip it.
- Apply the conflict table:

| Field | Winner | Action |
|---|---|---|
| Status / completion | **Attio** | Excel · Update a row → `Status` |
| Scope (`Item` / title) | **RAID** | Attio `PATCH /v2/tasks/{id}` → title |
| Due date | **RAID** | Attio PATCH → `deadline_at` |
| Owner / assignee | **RAID** | Attio PATCH → assignee |
| Deletions | **neither** | never propagate — see below |

- Every actual change → **Excel · Add a row into a table** on `tblSyncLog`:
  timestamp, direction, rowId, attioId, field, from, to.

**Only write when the values differ.** Wrap each update in a Condition
comparing old to new. Unconditional writes make tblSyncLog useless (every
row, every night) and multiply your Excel write volume by ten, which is
exactly how you find the 423 ceiling.

**Deletions never propagate.** A task missing from the Attio response means
it was not modified today — it does not mean it was deleted. There is no
safe way to tell those apart from a filtered list, so the flow never deletes
anything on either side. If something needs deleting, a human deletes it
twice.

---

## 3 · The leftovers → Claude

**Filter array** `Unmatched_raid` — `empty(coalesce(item()?['AttioID'],''))`,
excluding rows with `Status = done`.

**Filter array** `Unmatched_attio` — Attio tasks whose `id` appears in no
RAID row. Build the id list with a Select over the workbook rows first, then
`not(contains(outputs('KnownAttioIds'), item()?['id']))`.

**Early exit**: if both arrays are empty, log and terminate. Most nights,
after the first week, this is what happens.

Per [F3](00-foundation.md#f3--the-reusable-claude-action), rubric
`/Shared Documents/TaaSFlow-Agents/Rubrics/raid-attio-sync.txt`, `max_tokens` 3000.

```json
{
  "runDate": "@{convertFromUtc(utcNow(),'E. South America Standard Time','yyyy-MM-dd')}",
  "unmatched_raid":  @{take(body('Unmatched_raid'), 50)},
  "unmatched_attio": @{take(body('Unmatched_attio'), 50)}
}
```

**Parse JSON**:

```json
{
  "type": "object",
  "properties": {
    "link": {"type": "array", "items": {"type": "object", "properties": {
      "rowId": {"type":"string"}, "attioId": {"type":"string"},
      "why": {"type":"string"}}}},
    "create_attio": {"type": "array", "items": {"type": "object", "properties": {
      "rowId": {"type":"string"}, "title": {"type":"string"},
      "assignee": {"type":"string"}, "deadline_at": {"type":"string"}}}},
    "create_raid": {"type": "array", "items": {"type": "object", "properties": {
      "attioId": {"type":"string"}, "table": {"type":"string"},
      "client": {"type":"string"}, "item": {"type":"string"},
      "owner": {"type":"string"}, "due": {"type":"string"}}}},
    "ask": {"type": "array", "items": {"type": "object", "properties": {
      "reason": {"type":"string"}, "item": {"type":"string"},
      "action": {"type":"string"}, "rowId": {"type":"string"},
      "attioId": {"type":"string"}, "table": {"type":"string"},
      "client": {"type":"string"}, "item_text": {"type":"string"},
      "owner": {"type":"string"}, "due": {"type":"string"},
      "title": {"type":"string"}, "assignee": {"type":"string"},
      "deadline_at": {"type":"string"}}}}
  }
}
```

**Every ask carries the action that runs if John approves it** — `link`,
`create_attio`, `create_raid`, or `none` for a pure notification. `commit 2`
executes it as written; there is no second pass. An ask that cannot pick a
resolution uses `action: "none"` and explains why in `reason`.

---

## 4 · Apply

Four **Apply to each** loops, all **concurrency 1**.

**`link`** → Excel · Update a row, key `RowID` = `item()?['rowId']`, set
`AttioID` = `item()?['attioId']`. Validate first: a Condition confirming the
`attioId` actually exists in the fetched Attio list. The rubric forbids
inventing ids; the flow should not rely on that being honoured.

**`create_attio`** → `POST https://api.attio.com/v2/tasks` with title,
assignee, `deadline_at`. Take the returned `id` and immediately Excel ·
Update a row to set `AttioID` on the source row — otherwise tomorrow night
it is unmatched again and you create a second task, then a third.

**`create_raid`** → Excel · Add a row into a table (Switch on `table` as in
Bot 1), with `AddedBy = sync`, `AttioID` = `item()?['attioId']`, and a fresh
`RowID` guid.

**`ask`** → write the array to AgentState `attio-sync-ask-queue` and post a
numbered Teams digest to John.

**BOT-05b Sync Commit** is in the solution package: the same structure as
[BOT-01b](01-raid-updater.md#bot-01b--commit) — button trigger, index
parsing, range-guard, queue remainder rewrite — but it switches on the ask's
`action` field rather than a table name:

| `action` | What runs |
|---|---|
| `link` | Excel Update row, key `RowID` = `rowId`, set `AttioID` |
| `create_attio` | Attio `POST /v2/tasks`, then write the new id back to the source row **in the same iteration** |
| `create_raid` | Excel Add row, `AddedBy = sync-commit`, `AttioID` populated |
| `none` | nothing — approving just clears it from the queue |

---

## 5 · Cursor + log

Update `attio-sync-cursor` to `utcNow()` **only on success**, then the
AgentLog row: Bot `BOT-05`, Summary
`matched N · linked L · created A/R · asked Q`.

---

## The loop hazard

The failure mode to watch for: sync creates an Attio task from a RAID row,
fails to write back the `AttioID`, and creates it again tomorrow. Three
defences, all of which you should have:

1. `AddedBy = sync` on every row this flow creates, so you can always find
   them with a filter.
2. The `AttioID` write-back in the same iteration as the create.
3. The rubric's rule that the same item may not appear in both `create_raid`
   and `create_attio`.

Check tblSyncLog on the mornings of the dry-run nights specifically for the
same title appearing twice. That is the signal, and it is much cheaper to
catch against a copy of the workbook.
