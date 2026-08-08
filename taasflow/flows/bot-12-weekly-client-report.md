# Bot 12 · Weekly Client Report

**Purpose** — Friday reports assemble themselves; humans only review and send.
**Trigger** — Recurrence, Friday 14:00, Brasília.
**Rubric** — `/Rubrics/client-report.txt` + `_shared-voice.txt` · Output is
**prose** (markdown) — one Parse JSON only.
**Wave** — 4. Needs a full week of Bot 7 and Bot 14 data before it is worth running.

---

## Prerequisites

- `Clients` list has `Reports` populated. This flow loops clients where
  `Reports eq 'weekly'`.
- `tblWorkplan` has `AddedAt` and `Health` columns — the "changed this week"
  filter depends on them.
- SharePoint library `Reports` exists, with a folder per client.

---

## TRY scope

### 1. Get the client list

**SharePoint — Get items** `Clients`
Filter Query: `Reports eq 'weekly' and Status eq 'active'`

### 2. Apply to each client — **concurrency 1**

Concurrency 1 for the Excel reads and the OneDrive writes. Eight clients × ~40s
is under six minutes; there is no reason to parallelise and risk row collisions.

#### 2a. Pull the week's data

**Compose `weekStart`** → `@{startOfDay(addDays(utcNow(),-4))}` (Monday, from a
Friday run). **Compose `weekLabel`** → `@{formatDateTime(outputs('weekStart'),'yyyy-MM-dd')}`.

| Source | Action |
|---|---|
| RAID changed this week | Excel — List rows `tblWorkplan`, filter `Client eq '<name>'`, then **Filter array** on `AddedAt >= weekStart` **or** `Status` in (`done`,`blocked`,`awaiting-approval`) |
| RAID still open | same pull, `Status ne 'done'` |
| Attio activity 7d | HTTP GET Attio activities for the client record, filtered to the week |
| Meeting recaps | Excel — `tblWorkplan` where `AddedBy eq 'meeting-tasks'` and `AddedAt >= weekStart` |
| Metrics (optional) | Excel — `tblRanks` where `Client eq '<name>'` |

> **The metrics pull must be allowed to fail.** `tblRanks` is Bot 20 (Book 3) and
> may not exist yet. Put it in its own scope with **run after: is successful, has
> failed**, and pass `null` when it fails. The rubric is written to handle
> `"metrics": null` — a report that breaks because a Book 3 table is missing is
> a self-inflicted dependency.

#### 2b. Claude call

Model `claude-sonnet-5`, max_tokens 2000, temperature 0.
System = `/Rubrics/client-report.txt` + `\n\n` + `/Rubrics/_shared-voice.txt`.
Payload per the rubric's INPUT block.

**Parse JSON once** — envelope only. The report is
`body('Parse_envelope')?['content'][0]?['text']`, in markdown.

#### 2c. Render to HTML

Markdown → HTML with a **Compose**, not a connector. The rubric emits only
`## headings` and `- bullets`, so the conversion is three `replace()` calls
wrapped in a fixed template:

```
@{concat(
'<html><head><meta charset="utf-8"><style>',
'body{font:15px/1.6 -apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#1a2126;max-width:720px;margin:40px auto;padding:0 20px}',
'h2{font-size:12px;letter-spacing:1.4px;text-transform:uppercase;color:#a07830;margin:28px 0 8px;border-bottom:1px solid #e2e6e9;padding-bottom:5px}',
'li{margin:5px 0}',
'</style></head><body>',
replace(replace(replace(body('Parse_envelope')?['content'][0]?['text'],
  '## ', '</ul><h2>'), '
- ', '</h2><ul><li>'), '
', '</li><li>'),
'</ul></body></html>')}
```

That chain is fragile and it is meant to be temporary — it produces one stray
`</ul>` at the top which browsers ignore. It is here because it costs nothing.
The Word-template route via the Word Online (Business) premium action is the
real upgrade, and it is a **later** one: get the content right first, then make
it pretty. Nobody has ever lost a client over a stray closing tag.

#### 2d. Save the file

**SharePoint — Create file**
Folder Path `/Reports/@{items('Apply_to_each')?['Title']}`
File Name `@{outputs('weekLabel')}-weekly.html`
File Content — the composed HTML.

If the client folder does not exist, **Create new folder** first inside a scope
configured to continue on failure — "already exists" is a failure the flow should
shrug at.

#### 2e. Create the draft email

**Outlook HTTP** — `POST /v1.0/me/messages`:

```json
{
  "subject": "@{items('Apply_to_each')?['Title']} — weekly update, w/c @{outputs('weekLabel')}",
  "body": { "contentType": "HTML", "content": "<the same HTML>" },
  "toRecipients": [ { "emailAddress": { "address": "@{items('Apply_to_each')?['ContactEmail']}" } } ],
  "ccRecipients": [ { "emailAddress": { "address": "@{items('Apply_to_each')?['OwnerEmail']}" } } ],
  "isDraft": true
}
```

Owner cc'd, always. Parse the response for `webLink` — that is the link the
account owner clicks.

#### 2f. Tell the account owner

**Teams — Post message in a chat** → DM `OwnerEmail`:
```
@{items('Apply_to_each')?['Title']} report drafted — review & send: @{body('Create_draft')?['webLink']}
```

---

## Why these stay human-sent

Deliberate. The 30 seconds of review is what keeps quality trust — and the team
notices anything the bots misread before a client does. There is no toggle to
auto-send in this spec and there should not be one until the fleet has a year
behind it.

The corollary: if drafts start going out unedited every week, that is the signal
the rubric is right, not the signal to remove the human. The human is also the
thing that catches Bot 7 mis-attributing an action three weeks after it happened.

---

## CATCH / FINALLY

Per `shared/02-try-catch.md`. Put the **per-client body inside its own scope** so
one client's failure does not kill the other seven — configure the loop to
continue, collect failures into an array, and DM John a single "3 of 8 reports
failed: {clients}" at the end. A Friday afternoon where nobody gets a report
because Highlander's Attio call 500'd is the worst version of this bot.

---

## Test plan

1. Run against **one** client with `Reports eq 'weekly'`, with 2d/2e/2f disabled.
   Read the markdown. The test: does DONE THIS WEEK name outcomes, or activities?
   "Worked on GBP" anywhere means the rubric is not landing.
2. Check BLOCKED — NEEDS YOU contains only genuinely client-blocked items. An
   internal blocker in that section is the one mistake a client will notice.
3. Confirm a week with no real win **omits** the WINS section entirely.
4. Enable the file write. Open the HTML in a browser.
5. Enable the draft and the DM last. Have the account owner read three before the
   first one is sent.

## Known failure modes

| Symptom | Cause |
|---|---|
| Report full of activities, not outcomes | `_shared-voice.txt` not concatenated into the system prompt |
| Invented metrics | `metrics` sent as `{}` rather than `null` when tblRanks is empty |
| One failure kills all reports | Per-client scope missing; loop set to stop on first error |
| Draft has no client address | `ContactEmail` blank in the Clients list — validate before the loop and skip with a note |
| Report covers the wrong week | `weekStart` computed from a re-run on a different day — anchor to the trigger time, not `utcNow()` if you ever re-run manually |
