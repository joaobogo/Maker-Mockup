# F · Foundation

Build this once, before any bot. Roughly half a day. Every flow in Part 1
assumes all five sections below are done.

Work at `make.powerautomate.com` signed in as **john.kasprzak@taasflow.com**.

---

## F1 — Environment & connections

### F1.1 Create the solution — ⬜ you

Power Automate → **Solutions** → **+ New solution**

| Field | Value |
|---|---|
| Display name | `TaaSFlow Agents` |
| Name | `TaaSFlowAgents` |
| Publisher | new publisher — display `TaaSFlow`, name `taasflow`, prefix `taas` |
| Version | `1.0.0.0` |

The prefix matters and cannot be changed later. Everything in the shipped
solution package assumes `taas`. If you pick a different prefix you will be
renaming environment variables by hand.

Every flow lives inside this solution. A flow built outside a solution
cannot be moved into one afterwards — it has to be rebuilt. Do not build
"just a quick test flow" outside it.

### F1.2 Create the connections — ⬜ you

**Data → Connections → + New connection.** Create all six now, before
importing anything, so the import wizard has something to bind to:

- Office 365 Outlook
- Microsoft Teams
- Excel Online (Business)
- OneDrive for Business
- SharePoint
- Office 365 Groups *(needed for the Graph passthrough in Bots 1 and 2)*

Each is a one-time OAuth consent as you. No Azure app registration, no admin
consent, no tenant-wide permission grant.

The **HTTP** action is not a connection — it needs no consent, only the
premium licence in F1.3.

### F1.3 Licensing

The generic HTTP action is premium. You need **Power Automate Premium**
(~US$15/user/month) on your account only.

Flows run as you. Fabiana and Kaio receive Teams messages and read Excel
rows written under your identity, so they need no Power Automate licence at
all. This is the whole reason the fleet is one licence and not three.

---

## F2 — Secrets & rubrics in SharePoint

The pattern: **prompts are documents, not flow content.** Editing a bot's
behaviour means editing a text file. It never means opening the designer.

### F2.1 The site — ✅ done

The rubrics live in the existing **FlowGroup** site rather than a new one,
because it works with the SharePoint connector as-is and needed no site
provisioning:

```
taas_SiteUrl = https://netorgft20277289.sharepoint.com/sites/FlowGroup
```

> **Moving to a dedicated `TaaSFlow-Agents` site later is two edits**, not a
> rebuild: drag the `TaaSFlow-Agents` folder across in the browser, change
> `taas_SiteUrl`, and set `RUBRIC_ROOT` in `build.py` to `/Rubrics`. Worth
> doing if agent config in a client-work site bothers you; nothing depends
> on it.

### F2.2 The Rubrics library — ✅ done

All six rubrics are uploaded and live at:

```
/Shared Documents/TaaSFlow-Agents/Rubrics/
```

The `backups` subfolder (F5) exists alongside them. Files:

| File | Used by |
|---|---|
| `raid-updater.txt` | Bot 1 |
| `command-center.txt` | Bot 2 |
| `raid-review.txt` | Bot 3 |
| `crm-followup.txt` | Bot 4 |
| `voice.txt` | Bot 4 |
| `raid-attio-sync.txt` | Bot 5 |

Bot 6 has no rubric — it makes no model call.

Editing a bot from here on means opening the .txt in SharePoint, editing,
saving. The flows read them at runtime; nothing needs redeploying.

> **`voice.txt` is live but incomplete on purpose.** It needs 10 of
> Fabiana's real sent emails pasted in before Bot 4 goes live. The file says
> so at the top, in the uploaded copy too.

### F2.3 The AgentState list — ⬜ you

Custom list named **`AgentState`**.

| Column | Type | Notes |
|---|---|---|
| `Title` | Single line of text | rename to `Key` — this is the default Title column, reuse it |
| `Value` | Multiple lines of text | **plain text, not rich text** |

Setting `Value` to plain text is not optional. Rich text wraps everything in
`<div>` tags, and every cursor comparison and hash lookup in the fleet will
silently fail against HTML-wrapped values.

Seed these rows now:

| Key | Value |
|---|---|
| `raid-updater-cursor` | yesterday's date, ISO — e.g. `2026-08-07T00:00:00Z` |
| `raid-updater-seen-hashes` | `[]` |
| `raid-updater-pending-writes` | `[]` |
| `raid-updater-queue` | `[]` |
| `attio-sync-cursor` | yesterday's date, ISO |
| `attio-sync-ask-queue` | `[]` |

DNS baseline keys (`dns-<domain>-<type>`) are created by Bot 6 on its first
run. Do not seed them by hand.

### F2.4 The AgentLog list — ⬜ you

Custom list named **`AgentLog`**.

| Column | Type |
|---|---|
| `Title` | Single line of text — rename to `Bot` |
| `RunAt` | Date and time (include time) |
| `Summary` | Multiple lines, plain text |
| `Status` | Choice: `ok`, `failed`, `skipped` |

Every flow appends exactly one row per run. When something goes wrong three
weeks from now this list is the only record of what happened, so no flow is
finished until it writes here on both the success and failure paths.

Set a retention or a view filter on `RunAt` eventually — 6 flows × ~20
runs/day fills this up faster than you would expect.

### F2.5 The Domains list — ⬜ you

Custom list named **`Domains`** (Bot 6).

| Column | Type |
|---|---|
| `Title` | rename to `Domain` — e.g. `taasflow.com`, no scheme, no `www` |
| `Notes` | Multiple lines, plain text |

Add every domain you are responsible for, client domains included.

### F2.6 Environment variables — ⬜ you

**Solutions → TaaSFlow Agents → + New → More → Environment variable.**

| Display name | Name | Type |
|---|---|---|
| Anthropic API key | `taas_AnthropicKey` | Secret *(or Text — see below)* |
| Attio API key | `taas_AttioKey` | Secret *(or Text)* |
| RAID workbook path | `taas_WorkbookPath` | Text |
| SharePoint site URL | `taas_SiteUrl` | Text |
| John Teams UPN | `taas_JohnUpn` | Text |

`taas_WorkbookPath` is the full OneDrive/SharePoint path to the RAID
workbook. Keeping it in a variable is what makes the Bot 5 dry-run swap a
one-field edit instead of six flow edits.

> **Secret type needs Azure Key Vault.** If you do not have a Key Vault, use
> **Text** type for the two API keys. A Text environment variable is visible
> to anyone with access to the solution — acceptable for a single-user
> tenant, not acceptable if you later add makers. Revisit before you do.

Create these **before** importing the solution package. The flows reference
them by name, and an import that cannot resolve a reference lands the flow
in a broken state you have to repair action by action.

---

## F3 — The reusable Claude action

Copy this into every yellow flow. It is identical everywhere except the
model and the rubric filename.

**Action 1 — SharePoint · Get file content using path**

| Parameter | Value |
|---|---|
| Site Address | `@parameters('taas_SiteUrl')` |
| File Path | `/Shared Documents/TaaSFlow-Agents/Rubrics/<bot-rubric>.txt` |

Rename it `Get_rubric` so the reference below resolves.

**Action 2 — HTTP** *(premium)*

```
Method: POST
URI:    https://api.anthropic.com/v1/messages

Headers:
  x-api-key:          @{parameters('taas_AnthropicKey')}
  anthropic-version:  2023-06-01
  content-type:       application/json

Body:
{
  "model": "claude-sonnet-5",
  "max_tokens": 4000,
  "system": @{body('Get_rubric')},
  "messages": [
    { "role": "user", "content": @{string(variables('InputBundle'))} }
  ]
}
```

`claude-opus-5` for Bot 2 only. Everything else runs Sonnet.

**Action 3 — Parse JSON** on the response envelope:

```
Content: @body('HTTP')
Schema:
{
  "type": "object",
  "properties": {
    "content": {
      "type": "array",
      "items": { "type": "object",
                 "properties": { "type": {"type":"string"},
                                 "text": {"type":"string"} } }
    },
    "stop_reason": { "type": "string" }
  }
}
```

The model's text is then `@body('Parse_response')?['content'][0]['text']`.

**Action 4 — Parse JSON** again, on that text, using the per-bot schema in
each bot's doc. Bots that return prose (Bot 2) skip this action.

### Three things that will bite you

**Timeouts.** Set the HTTP action's **Settings → Timeout** to `PT5M`. The
default retry policy will re-POST a request that is merely slow, and you pay
for both.

**Retries.** Settings → Retry Policy → **Exponential**, count 3. A 529 from
the API is normal and transient; without this the whole run fails on one.

**`max_tokens` truncation.** If `stop_reason` comes back `max_tokens` the
JSON in `content[0].text` is cut off mid-object and Parse JSON fails with a
message that does not mention truncation at all. Add a Condition after
Action 3: if `stop_reason` is not `end_turn`, skip the write path and log
`Status=failed` with the stop reason in `Summary`. Every bot doc below
includes this check.

---

## F4 — Error handling

Identical in all six flows.

1. Put all real work inside a **Scope** named `Try`.
2. Add a second **Scope** named `Catch`, after it.
3. On `Catch`: **… → Configure run after → has failed** ✓ **has timed out** ✓
   (untick *is successful*).
4. Inside `Catch`:
   - **Teams · Post message in a chat with Flow bot** → recipient
     `@parameters('taas_JohnUpn')`, message:
     ```
     ⚠️ BOT-0X <name> failed
     @{result('Try')[0]['error']['message']}
     ```
   - **SharePoint · Create item** in `AgentLog` — Bot, RunAt `utcNow()`,
     Status `failed`, Summary `@{string(result('Try'))}`.
5. Add a **Terminate** action after `Catch` with status `Failed`, run-after
   `is successful`. Without it the run reports success and the failure never
   surfaces in the run history.

`result('Try')` returns an array of every action result in the scope. Index
`[0]` is the first failure, which is almost always the one you want.

### Timezone

Set the timezone **inside the Recurrence trigger** — `(UTC-03:00) Brasilia`.

Never do UTC arithmetic in expressions. Brazil has suspended DST, but the
Windows timezone id `E. South America Standard Time` handles any future
reinstatement automatically and hardcoded `addHours(utcNow(), -3)` does not.

Where a flow needs the local date inside an expression, use:

```
convertFromUtc(utcNow(), 'E. South America Standard Time', 'yyyy-MM-dd')
```

---

## F5 — Conventions

**Naming.** `BOT-01 RAID Updater`, `BOT-02 Command Center Brief`, … Zero-padded
so they sort correctly and grep correctly.

**Ordered writes.** Every `Apply to each` that writes anything:
**Settings → Concurrency Control → On → Degree of Parallelism = 1**.
Parallel writes to one Excel table produce 423 locks and interleaved rows.
Ordered writes beat fast writes here, always.

**Excel tables.** Actions target named tables, never ranges. In the workbook:
select the range → **Insert → Table** → name it in the Table Design tab.

| Table | Contains |
|---|---|
| `tblWorkplan` | delivery work |
| `tblWeeklyRAID` | risks, assumptions, issues, dependencies |
| `tblCRM` | prospects and deals |
| `tblSyncLog` | Bot 5 change log |

Add a `RowID` column to each table, populated with a unique value. **Excel
updates require a key column** — without one, Bots 3 and 5 can read rows but
can never write back to them.

On every **List rows present in a table**: Settings → **Pagination On**,
threshold `5000`. The default returns 256 rows and truncates in silence.

**Workbook location.** Keep the workbook in SharePoint or OneDrive, not on a
local drive, and do not leave it open in the desktop Excel app while flows
run — desktop Excel takes a lock that produces the 423 errors Bot 1's
pending-writes queue exists to survive.

**Backups.** Monthly: Solutions → **Export** → unmanaged `.zip` → drop it in
`Rubrics/backups`. That is your version control. Do it the first day too,
right after the six flows import cleanly — that zip is your rollback point.
