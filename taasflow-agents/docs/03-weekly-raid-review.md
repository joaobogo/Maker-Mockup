# BOT-03 · Weekly RAID Review

**PA + Claude** · Monday 08:00, Brasilia

Deterministic hygiene sweep of the RAID workbook, then a model pass that
ranks by consequence and writes the team report plus per-owner DMs.

| | |
|---|---|
| Connections | Teams · Excel · SharePoint · HTTP |
| Rubric | `/Shared Documents/TaaSFlow-Agents/Rubrics/raid-review.txt` |
| Model | `claude-sonnet-5` |

The split matters: **Power Automate finds the problems, the model ranks
them.** Filtering rows is deterministic work with a right answer, and paying
a model to do it means paying for a chance of getting it wrong.

---

## Trigger

**Recurrence** — 1 Week, timezone `(UTC-03:00) Brasilia`, on Monday, hour 8,
minute 0.

---

## 1 · Read the workbook

**List rows present in a table** × 3, **pagination on, threshold 5000**.

---

## 2 · Deterministic pre-filter

Four **Filter array** actions over `body('List_workplan')?['value']` (and
`tblWeeklyRAID` where relevant). No model involved.

First, **Compose** `Today`:

```
@{convertFromUtc(utcNow(), 'E. South America Standard Time', 'yyyy-MM-dd')}
```

**`Filter_no_owner`**
```
@and(empty(trim(coalesce(item()?['Owner'], ''))),
     not(equals(toLower(coalesce(item()?['Status'],'')), 'done')))
```

**`Filter_no_due`**
```
@and(empty(trim(coalesce(item()?['Due'], ''))),
     equals(toLower(coalesce(item()?['Status'],'')), 'open'))
```

**`Filter_overdue`**
```
@and(not(empty(trim(coalesce(item()?['Due'], '')))),
     less(item()?['Due'], outputs('Today')),
     equals(toLower(coalesce(item()?['Status'],'')), 'open'))
```

**`Filter_stale_touch`** — over `tblCRM`
```
@and(not(empty(trim(coalesce(item()?['NextTouch'], '')))),
     less(item()?['NextTouch'], outputs('Today')),
     not(contains(createArray('closed','lost'), toLower(coalesce(item()?['Stage'],'')))))
```

> **Dates must be strings in `yyyy-MM-dd` for these comparisons to work.**
> String comparison on ISO dates sorts correctly; on `dd/mm/yyyy` it does
> not, and every overdue filter will quietly return garbage. Set the Excel
> action's **DateTime Format** to `ISO 8601`, and format the Due column as
> text in the workbook if Excel keeps helpfully reformatting it.
> Verify this on the first run before trusting any output.

**Compose** `CountsByOwner` — a Select over all rows grouped by owner, or
simply four `length(...)` expressions over filtered arrays for John,
Fabiana, Kaio and blank. Four expressions is less clever and easier to read
six months from now.

---

## 3 · Claude call

Per [F3](00-foundation.md#f3--the-reusable-claude-action), rubric
`/Shared Documents/TaaSFlow-Agents/Rubrics/raid-review.txt`, `max_tokens` 3000.

`InputBundle`:

```json
{
  "today": "@{outputs('Today')}",
  "flagged": {
    "no_owner":    @{body('Filter_no_owner')},
    "no_due":      @{body('Filter_no_due')},
    "overdue":     @{body('Filter_overdue')},
    "stale_touch": @{body('Filter_stale_touch')}
  },
  "counts_by_owner": @{outputs('CountsByOwner')},
  "all_rows": {
    "tblWorkplan":   @{body('List_workplan')?['value']},
    "tblWeeklyRAID": @{body('List_weekly')?['value']},
    "tblCRM":        @{body('List_crm')?['value']}
  }
}
```

**Early exit.** Add a Condition before the call: if all four filtered arrays
are empty, skip the model entirely, post "RAID clean — nothing flagged this
week" to the team channel, log, and terminate. A clean week should cost
nothing and should still produce a message, because silence is
indistinguishable from a broken flow.

**Parse JSON** on the response text:

```json
{
  "type": "object",
  "properties": {
    "report": {"type": "string"},
    "dms": {
      "type": "array",
      "items": {"type": "object", "properties": {
        "owner": {"type": "string"}, "text": {"type": "string"}}}
    },
    "health": {
      "type": "array",
      "items": {"type": "object", "properties": {
        "table":  {"type": "string"}, "rowId":  {"type": "string"},
        "health": {"type": "string"}, "why":    {"type": "string"}}}
    }
  }
}
```

---

## 4 · Post

**Teams · Post message in a channel** → the team channel, message
`@body('Parse_review')?['report']`.

**Owner → UPN lookup.** One **Compose** action named `OwnerMap`:

```json
{
  "John":     "john.kasprzak@taasflow.com",
  "Fabiana":  "fabiana@taasflow.com",
  "Kaio":     "kaio@taasflow.com"
}
```

**Apply to each** over `dms` (concurrency 1):

- **Condition**: `@not(empty(coalesce(outputs('OwnerMap')?[item()?['owner']], '')))`
  — an unmapped owner name is skipped, not posted to a broken address.
- **Teams · Post message in a chat with Flow bot** → recipient
  `@{outputs('OwnerMap')[item()?['owner']]}`, message `@{item()?['text']}`.

Fill in the real addresses for Fabiana and Kaio before first run. Keeping
the map in a Compose action rather than a SharePoint list is deliberate —
three people, one place, visible in the run history when a DM goes missing.

---

## 5 · Optional write-back

Only if `tblWorkplan` has a **`RowID`** column and a **`Health`** column.
Excel updates need a key column; without one, skip this step entirely
rather than trying to update by row index — row indexes shift under you.

**Apply to each** over `health` (concurrency 1) → **Excel · Update a row**:

| Parameter | Value |
|---|---|
| Table | `tblWorkplan` |
| Key Column | `RowID` |
| Key Value | `@{item()?['rowId']}` |
| Health | `@{item()?['health']}` |

Wrap it in its own scope with run-after on failure → append the failure to
the AgentLog Summary and carry on. A failed write-back must not cost you the
report, which is the part people actually read.

---

## 6 · Log

**AgentLog** row: Bot `BOT-03`, Status `ok`, Summary
`overdue N · unowned M · undated P · stale Q · DMs R`.

Those five numbers over time are a trend line for whether the workbook is
getting better or worse — which is more useful than any single week's
report.
