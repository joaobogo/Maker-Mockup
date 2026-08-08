# Bot 7 · Meeting → Tasks

**Purpose** — every client call becomes RAID rows and a recap nobody has to write.
**Trigger** — Recurrence, every 30 min, 08:00–20:00 Mon–Fri, `E. South America Standard Time`.
**Connections** — HTTP (Attio + Claude), Excel Online (Business), Teams, SharePoint.
**Rubric** — `/Rubrics/meeting-tasks.txt` · **Schema** — `schemas/bot07-meeting-tasks.json`
**Wave** — 3. Build after Bot 17 and Bot 15 have proved the pattern.

---

## Trigger

Recurrence · Interval 30 · Frequency Minute
**Advanced:** At these hours `8,9,10,11,12,13,14,15,16,17,18,19,20`,
At these minutes `0,30`, On these days `Mon,Tue,Wed,Thu,Fri`,
Time zone `E. South America Standard Time`.

---

## TRY scope

### 1. Capture the run start

**Compose `runStartedUtc`** → `@{utcNow()}`

Capture it now, not at the end. See `shared/03-cursor-and-dedupe.md`.

### 2. Read the cursor

**SharePoint — Get items**
List `AgentState` · Filter Query `Title eq 'meeting-tasks-cursor'` · Top 1

**Compose `cursor`**
```
@{if(empty(body('Get_cursor')?['value']), addDays(utcNow(),-1), first(body('Get_cursor')?['value'])?['Value'])}
```

### 3. Pull new transcripts from Attio

**HTTP** — GET `https://api.attio.com/v2/notes`
Headers: `Authorization: Bearer @{body('Get_attio_secret')?['value']}`
Queries: `limit=50`, `sort=-created_at`

Attio's notes endpoint does not filter by date server-side, so pull the newest 50
and filter locally — at 30-minute intervals you will never come close to 50 new
notes, and this avoids a paging loop you would otherwise have to maintain.

**Filter array `newNotes`**
From `@{body('HTTP_Attio_notes')?['data']}`
Condition: `@{item()?['created_at']}` **is greater than** `@{outputs('cursor')}`

Do the same against your call-recording endpoint if recordings and notes are
separate objects in your workspace, and `union()` the two arrays.

### 4. Exit quietly when nothing is new

**Condition** — `@{length(body('Filter_newNotes'))}` is equal to `0`
**If yes:** update the cursor (step 8), then **Terminate** with status
`Succeeded`. Most runs land here. A run that exits quietly is the bot working.

### 5. Apply to each new transcript — **concurrency 1**

Settings → Concurrency Control → On → Degree of parallelism **1**.
Excel row writes are not safe in parallel.

#### 5a. Identify the client

**SharePoint — Get items**, list `Clients`, Filter Query `Status eq 'active'`

**Filter array `matchedClient`**
From `@{body('Get_clients')?['value']}`
Condition:
```
@{contains(toLower(item()?['Domains']), toLower(coalesce(items('Apply_to_each')?['parent_object']?['domain'], 'zzz-no-match')))}
```

If the Attio note carries a company record id, match on `AttioRecordId` instead —
exact-id matching beats domain-string matching every time it is available.

**Condition** — `@{length(body('Filter_matchedClient'))}` equals `0` → append the
note id to a `unmatched` array variable and **skip to the next item**. Do not
guess the client. An unmatched transcript goes into the Teams digest at step 7 so
a human can map it in ten seconds.

#### 5b. Get the client's open RAID rows

**Excel — List rows present in a table**
Table `tblWorkplan` · Filter Query
`Client eq '@{first(body('Filter_matchedClient'))?['Title']}' and Status ne 'done'`

> The Excel connector's `$filter` is limited and case-sensitive. If it misbehaves,
> pull the table unfiltered with **Top Count 5000** and use a **Filter array**
> instead. Slower, but it will not silently return an empty set — which would
> make the model duplicate every existing row.

**Select `openRaidSlim`** — map to only `item`, `owner`, `due`, `status`.
Sending 12 columns of a 40-row table burns input tokens for nothing.

#### 5c. Build the payload

**Compose `payload`**
```
@{string(json(concat('{',
  '"client":', string(first(body('Filter_matchedClient'))?['Title']), ',',
  '"meeting_date":', string(formatDateTime(items('Apply_to_each')?['created_at'],'yyyy-MM-dd')), ',',
  '"source_url":', string(items('Apply_to_each')?['web_url']), ',',
  '"attendees":', string(items('Apply_to_each')?['attendees']), ',',
  '"transcript":', string(items('Apply_to_each')?['content_plaintext']), ',',
  '"open_raid":', string(body('Select_openRaidSlim')),
'}')))}
```

Simpler and less brittle: use a **Compose** with the object typed out in the
expression editor as real JSON and PA's own token insertion. String-concatenating
JSON breaks the first time a transcript contains a double quote. If you build it
by concatenation, wrap every string value in `string()` as above — that is what
escapes the quotes.

#### 5d. Claude call

Per `shared/01-claude-http-action.md`. Model `claude-sonnet-5`, max_tokens 2000,
temperature 0, system = `/Rubrics/meeting-tasks.txt`, user = `payload`.

Then **Parse JSON** ×2 (envelope, then `bot07-meeting-tasks.json`).

#### 5e. Write the actions

**Apply to each** over `@{body('Parse_bot07')?['actions']}` — concurrency 1.

**Excel — Add a row into a table**, `tblWorkplan`:

| Column | Value |
|---|---|
| Client | `@{body('Parse_bot07')?['client']}` |
| Item | `@{items('Apply_to_each_action')?['item']}` |
| Owner | `@{items('Apply_to_each_action')?['owner']}` |
| Due | `@{items('Apply_to_each_action')?['due']}` |
| Priority | `@{items('Apply_to_each_action')?['priority']}` |
| Status | `open` |
| Source | `@{items('Apply_to_each')?['web_url']}` |
| AddedBy | `meeting-tasks` |
| AddedAt | `@{convertFromUtc(utcNow(),'E. South America Standard Time','yyyy-MM-dd HH:mm')}` |

#### 5f. Write the risks

**Apply to each** over `@{body('Parse_bot07')?['risks']}` →
**Excel — Add a row**, `tblWeeklyRAID`: Type `risk`, Item `@{item()}`,
Client, Source, AddedBy `meeting-tasks`, AddedAt.

#### 5g. Post the recap

**Teams — Post message in a chat or channel**
Post as `Flow bot` · Post in `Channel` · Team `@{first(body('Filter_matchedClient'))?['TeamsGroupId']}` ·
Channel `@{first(body('Filter_matchedClient'))?['TeamsChannelId']}`

```
**Call recap — @{body('Parse_bot07')?['client']} · @{formatDateTime(items('Apply_to_each')?['created_at'],'dd MMM')}**

@{body('Parse_bot07')?['recap']}

**Decided**
@{join(body('Parse_bot07')?['decisions'], '
• ')}

**Actions**
@{join(select(body('Parse_bot07')?['actions'], concat('• ', item()['item'], ' — ', if(empty(item()['owner']),'unassigned',item()['owner']), if(empty(item()['due']),'',concat(' (', item()['due'], ')')))), '
')}

[Recording](@{items('Apply_to_each')?['web_url']})
```

> `join()` with a literal newline inside the expression is fiddly in the PA
> editor. If it fights you, build the bullet list with a **Select** action and
> join on `'\n'` in a Compose instead.

### 6. Handle the `updates` array

The rubric returns `updates` for calls that changed an existing item rather than
creating one. **Do not auto-patch Excel rows** in v1 — matching on a fuzzy
`matches_existing` string will eventually update the wrong row.

Instead: post them to the client channel under `**Changed**` and let a human move
them. Auto-patching is a v2 feature and needs a row id round-trip to be safe.

### 7. Unmatched digest

If the `unmatched` array is non-empty, **Teams — Post message** to John:
"{n} transcripts had no client match: {ids}. Map the domain in the Clients list."

### 8. Advance the cursor — last action in TRY

**SharePoint — Update item**, `AgentState`, id from step 2,
`Value` = `@{outputs('runStartedUtc')}`

---

## CATCH / FINALLY

Per `shared/02-try-catch.md`. AgentLog: `ItemsIn` = count of `newNotes`,
`ItemsOut` = total rows written, tokens from the last `usage` object.

---

## Test plan

1. Set the cursor manually to a date before a known call (the Jul 31 Highlander
   call is the reference transcript), run once, read the output **before**
   letting it write. Comment out the Excel and Teams actions for the first run.
2. Confirm the dedupe: re-run against the same transcript with the RAID rows now
   populated. The second run should produce **zero** new actions. If it produces
   the same actions again, `openRaidSlim` is arriving empty — check the Excel
   filter (step 5b) first, it is almost always that.
3. Break it on purpose: rename the rubric file. Confirm the Catch fires, posts to
   `#bot-alerts`, terminates as Failed, and **the cursor did not move**.

## Known failure modes

| Symptom | Cause |
|---|---|
| Same actions added every 30 min | `openRaidSlim` empty — Excel filter query returning nothing |
| Recap posted to the wrong channel | `TeamsChannelId` copied from the wrong client row |
| Parse JSON fails intermittently | Model fenced its output — add the fence-stripping Compose |
| Cursor jumps forward on a failed run | Cursor advance sitting in FINALLY instead of end-of-TRY |
| Transcripts silently skipped | Domain in the Attio note not in `Clients.Domains` — check the unmatched digest |

## v2 — not now

Teams-native transcripts via Entra HTTP `GET /me/onlineMeetings/{id}/transcripts`.
The permissions review takes longer than this entire build. Add it as a second
source once the Attio path has run clean for a month.
