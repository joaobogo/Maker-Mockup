# Bot 10 · Follow-Up Chaser

**Purpose** — nothing you sent dies waiting for a reply; no meeting ends without
its follow-up. Conversation-driven, so it catches everything the CRM tab does not
know about.
**Trigger** — Recurrence, 08:15 Mon–Fri, Brasília.
**Rubric** — `/Rubrics/chaser.txt` · **Schema** — `schemas/bot10-chaser.json`
**Wave** — 2.

---

## Prerequisites

- **Outlook mail folder `Chases`** created by hand under Drafts' parent. Get its
  folder id once (`GET /v1.0/me/mailFolders?$filter=displayName eq 'Chases'`) and
  store it in AgentState as `chases-folder-id`.
- `tblCRM` populated. This flow **excludes** everyone on it — Bot 4 owns them.

---

## TRY scope

### 1. Sent items

**Outlook — Get emails (V3)**
Folder `Sent Items` · Top 100 · Include attachments `No`

**Filter array `sentRecent`** — `receivedDateTime` (the connector reports sent
time here for Sent Items) greater than `@{addDays(utcNow(),-14)}`.

### 2. Inbox, for reply matching

**Outlook — Get emails (V3)** · Folder `Inbox` · Top 200 · last 14 days.

We match on `conversationId`, which is why both pulls must cover the same window.
200 is the practical ceiling before the connector starts paging; if your inbox
runs hotter than that, narrow to 7 days rather than raising the top count.

### 3. Deterministic filter — no model involved

Build `@{body('Select_inboxConvIds')}` — a **Select** over the inbox array
producing `conversationId` + `receivedDateTime`.

**Filter array `candidates`** over `sentRecent`, keeping items where **all** hold:

| Test | Expression |
|---|---|
| No newer inbox message in the thread | `equals(length(filter(body('Select_inboxConvIds'), and(equals(item()['cid'], item()['conversationId']), greater(item()['at'], item()['sentAt'])))), 0)` |
| Older than 48 business hours | see below |
| Has an external recipient | `not(contains(item()['toRecipients'], outputs('internalDomain')))` |
| Not on the CRM tab | `equals(length(filter(body('Select_crmEmails'), equals(toLower(item()), toLower(item()['to'])))), 0)` |

> PA's Filter array cannot nest `item()` from two different arrays cleanly. In
> practice: build the inbox conversation-id list as a flat **array of strings**
> with a Select, then the "no reply" test collapses to
> `not(contains(body('Select_inboxConvIds'), item()?['conversationId']))`.
> You lose the "newer than" nuance — a thread where they replied and then we
> replied again drops out — which is the correct behaviour anyway, since our own
> later message resets the clock.

**48 business hours** — do not try to express this in one PA expression. Compute
it as a **Compose `cutoff`** before the filter:

```
@{if(equals(dayOfWeek(utcNow()), 1), addDays(utcNow(),-4),
   if(equals(dayOfWeek(utcNow()), 2), addDays(utcNow(),-4),
      addDays(utcNow(),-2)))}
```

Monday and Tuesday reach back across the weekend; every other day is a flat two
days. Crude, correct in practice, and readable six months from now — which a
nested business-day calculation will not be.

### 4. Yesterday's external meetings

**Outlook — Get calendar view of events (V3)**
Start `@{addDays(startOfDay(utcNow()),-1)}` · End `@{startOfDay(utcNow())}`

**Filter array `externalMeetings`** — has at least one attendee whose address is
not on your internal domain, and `isCancelled` is false.

Then filter again: keep meetings with **no** sent mail to those attendees since
the meeting ended. Reuse `sentRecent` for the check.

### 5. Exit quietly

`length(candidates) + length(externalMeetings)` equals `0` → AgentLog, Terminate
Succeeded. Common on a Monday.

### 6. Claude call — one call, the whole batch

Model `claude-sonnet-5`, max_tokens 2500, temperature 0.
System = `/Rubrics/chaser.txt` **concatenated with** `/Rubrics/_shared-voice.txt`.

Two "Get file content using path" actions, joined in a Compose:
```
@{concat(body('Get_chaser_rubric'), '

', body('Get_shared_voice'))}
```
The banned-phrase list is not optional here — it is the difference between a
draft John sends and a draft John rewrites.

Payload per the rubric's INPUT block. `last_message` is our own sent body,
truncated to 800 chars — the model needs enough to tell a question from an FYI,
not the whole thread.

Parse JSON ×2 → `bot10-chaser.json`.

### 7. Create the drafts

**Apply to each** over `@{body('Parse_bot10')?['chase']}` — concurrency 1.

1. **Outlook HTTP** — `POST /v1.0/me/messages/{originalMessageId}/createReply`
   Use the sent message's id so the draft lands **in-thread**. Carry the id
   through from `candidates` — this is why `conversation_id` is in the schema and
   why the rubric is told to echo it back.
2. **Outlook HTTP** — `PATCH /v1.0/me/messages/{draftId}` with the draft body.
3. **Outlook HTTP** — `POST /v1.0/me/messages/{draftId}/move`
   body `{"destinationId":"@{outputs('chasesFolderId')}"}`

Moving them out of the general Drafts pile is what makes this reviewable: one
folder, opened once a morning, every item is a decision to send or delete.

### 8. Tell John

**Teams — Post message in a chat** → DM John:
```
**Chases drafted: @{length(body('Parse_bot10')?['chase'])}**
@{join(select(body('Parse_bot10')?['chase'], concat('• ', item()['to'], ' — ', item()['subject'])), '
')}

Skipped @{length(body('Parse_bot10')?['skip'])}: @{join(select(body('Parse_bot10')?['skip'], concat(item()['subject'], ' (', item()['reason'], ')')), '; ')}
```

Post the skip list with reasons. It is how you audit calibration without opening
the flow, and the first week it will tell you immediately whether the model
understands "we owe the next step".

---

## CATCH / FINALLY

Per `shared/02-try-catch.md`. AgentLog `ItemsIn` = candidates + meetings,
`ItemsOut` = chases drafted.

---

## The Bot 4 overlap rule

Deliberate, and it only works if the filter in step 3 actually runs:

- **Bot 4** owns anyone on the CRM tab. Sales conversations, its cadence.
- **Bot 10** owns everyone else. Client delivery threads, meeting follow-ups.

The CRM-email exclusion is not a nice-to-have. Without it a prospect gets two
different chases from two different bots on the same morning, and you find out
when they reply asking which one to answer.

---

## Test plan

1. Run with the draft-creation actions disabled. Read the `chase` and `skip`
   arrays. The first thing to check: does anything in `chase` describe a thread
   where **we** owe the next step? If so, the model is not reading our last
   message — check that `last_message` is populated and is our text, not theirs.
2. Confirm every candidate appears exactly once across `chase` + `skip`. A
   candidate missing from both means the model dropped it, and silent drops are
   the one failure this bot cannot afford.
3. Send yourself a test thread from an external address, wait past the cutoff,
   confirm it is caught.
4. Add someone to `tblCRM` and confirm they stop appearing.

## Known failure modes

| Symptom | Cause |
|---|---|
| Chases on threads where we owe the reply | `last_message` empty or holding their text |
| Drafts not in-thread | Using "Create draft" instead of `createReply` on the original id |
| Someone chased by both Bot 4 and Bot 10 | CRM exclusion filter comparing display names to addresses |
| Everything chased on Monday | `cutoff` not reaching back over the weekend |
| Drafts folder move fails 404 | `chases-folder-id` stale — folder ids change if the folder is recreated |
