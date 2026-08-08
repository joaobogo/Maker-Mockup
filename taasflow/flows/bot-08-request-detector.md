# Bot 8 · Client Request Detector

**Purpose** — the 30-minute fast lane for "can we get X by Friday" buried in chat.
Nothing client-asked ever silently evaporates.
**Trigger** — Recurrence, every 30 min, 08:00–20:00 Mon–Fri, Brasília.
**Rubric** — `/Rubrics/request-detector.txt` · **Schema** — `schemas/bot08-request-detector.json`
**Wave** — 3. Build after Bot 7.

This is Bot 1's pipeline at higher frequency with a narrower rubric. Reuse the
same pulls, with a **separate cursor key** and the **shared** hash list.

---

## Prerequisite — the one-sentence rubric edit

Before this flow goes live, edit Book 1's Bot 1 rubric: drop DELIVERABLE/request
detection, keep risks, decisions, CRM signals, and add:

> "Client requests and deliverables are handled by the request detector — do not
> output them here."

Skip this and both bots log the same request. The hash list stops the double
write, so you will not see an error; you will just see Bot 1's output mysteriously
thin out. See `shared/03-cursor-and-dedupe.md`.

---

## TRY scope

### 1–2. Run start + cursor

**Compose `runStartedUtc`** → `@{utcNow()}`
**Get items** `AgentState` where `Title eq 'request-detector-cursor'`
**Compose `cursor`** → default `@{addHours(utcNow(),-2)}` when empty.

Two hours, not one day. A cold start on this bot reads every message of the
previous day through the model for nothing.

### 3. Pull mail

**Outlook — Get emails (V3)**
Folder `Inbox` · Only unread `No` · Include attachments `No` · Top 50
Search Query — leave empty; filter locally on `receivedDateTime` against the
cursor with a **Filter array**. The connector's date filtering is unreliable
across timezones and this is a small array.

### 4. Pull Teams chats

**Entra HTTP** (HTTP with Microsoft Entra ID, preauthorized) — base
`https://graph.microsoft.com`:

```
GET /v1.0/me/chats?$expand=members&$top=50
```

then per chat:

```
GET /v1.0/chats/{id}/messages?$top=20
```

**Cheaper alternative, use this first:** if the client conversations you care
about live in channels rather than 1:1 chats, iterate the `Clients` list and call
`GET /v1.0/teams/{TeamsGroupId}/channels/{TeamsChannelId}/messages?$top=20`.
That is one call per client instead of one per chat, and it is the path Bot 7
already needs.

**Filter array** on `createdDateTime` > cursor, and drop messages where
`from.user.id` is your own.

### 5. Dedupe against the shared hash list

Per `shared/03-cursor-and-dedupe.md`:

- **Get items** `AgentState` where `Title eq 'seen-hashes'`
- **Compose `seenList`** → `@{split(first(body('Get_seen'))?['Value'], ',')}`
- Per candidate, **Compose `itemHash`** with the shared hash expression
- **Filter array `fresh`** → `@{contains(outputs('seenList'), item()['hash'])}`
  is equal to `false`

Compute the hashes in a **Select** over the whole candidate array, not in a loop
with a per-item Compose — one Select is one action, a loop is one action per
message and burns your daily action budget on a bot that fires 24 times a day.

### 6. Exit quietly

**Condition** — `length(fresh)` equals `0` → advance cursor, Terminate Succeeded.
**This is the overwhelming majority of runs.** 24 runs a weekday, and most
half-hour windows contain nothing new at all.

### 7. Claude call — **one call for the whole batch**

Not one call per message. Send the entire `fresh` array in a single payload:

```json
{
  "now": "<convertFromUtc(utcNow(),'E. South America Standard Time')>",
  "clients": [ ...Select of the Clients list: name, domains, contacts... ],
  "messages": [ ...the fresh array, slimmed to the rubric's INPUT shape... ]
}
```

Model `claude-sonnet-5`, max_tokens 1500, temperature 0.
Batching is what makes this bot cost ~$6/month instead of ~$60.

**Slim the messages** with a Select before sending: `source`, `id`, `url`,
`from`, `from_domain`, `to`, `sent`, `subject`, and `body` truncated to 1500
chars via `substring(item()['body'], 0, min(1500, length(item()['body'])))`.

Parse JSON ×2 → `bot08-request-detector.json`.

### 8. Route by confidence

**Apply to each** over `@{body('Parse_bot08')?['requests']}` — concurrency 1.

**Switch** on `@{items('Apply_to_each')?['confidence']}`:

**Case `high`:**
1. **Excel — Add a row**, `tblWorkplan`: Client, Item = `request`, Owner =
   `suggested_owner`, Due, Priority, Status `open`, Source = `source_url`,
   AddedBy `request-detector`, AddedAt.
2. **Teams — Post message in a chat** → DM the suggested owner:
   ```
   New client request logged — yours?

   **@{items('Apply_to_each')?['client']}**: @{items('Apply_to_each')?['request']}
   > "@{items('Apply_to_each')?['quote']}"
   @{if(empty(items('Apply_to_each')?['due']), '', concat('Due: ', items('Apply_to_each')?['due']))}
   [Source](@{items('Apply_to_each')?['source_url']})
   ```
   Resolve the owner's email from the `Clients` list — never DM a name string.
   If `suggested_owner` is empty, DM John.

**Case `medium` / `default`:**
Append to a `digest` array variable. One Teams DM to John at the end of the run
with all of them — the Bot 1b commit pattern. Never one DM per low-confidence
item; that is how a useful bot becomes a muted bot in a week.

### 9. Write the hashes — once, at the end

Append every processed hash (high **and** low — a low-confidence item you looked
at should not come back through Bot 1), trim to 500:

```
@{join(take(reverse(union(variables('newHashes'), outputs('seenList'))), 500), ',')}
```

**SharePoint — Update item** on the `seen-hashes` row. One write per run.

### 10. Advance the cursor — last action in TRY

---

## CATCH / FINALLY

Per `shared/02-try-catch.md`.

> **Alert throttling:** this bot runs 24×/weekday. A persistent failure posts 24
> alerts to `#bot-alerts` in a day. In the Catch, before posting, check an
> AgentState key `alert-last:request-detector` and skip the post if it is less
> than 2 hours old. Cheap, and it is the difference between an alert channel
> people read and one they mute.

---

## Test plan

1. Send yourself a message from a client domain reading "can you get us the
   updated keyword list by Friday?". Confirm it comes back `high` with a due date
   resolved to the actual Friday.
2. Send "how's the campaign going?" — confirm it does **not** appear. A status
   enquiry is not a request. If it appears, the rubric's NOT-A-REQUEST list is
   not reaching the model — check the system prompt is the file, not a paste.
3. Run twice in a row with no new messages. Confirm both runs terminate
   Succeeded with zero Claude calls and zero writes.
4. Confirm Bot 1's next 2-hour sweep does **not** re-log the request you already
   caught. If it does, the two bots are writing to different AgentState rows —
   check the key is exactly `seen-hashes` in both.

## Known failure modes

| Symptom | Cause |
|---|---|
| Same request logged twice, hours apart | Bot 1 and Bot 8 not sharing `seen-hashes` |
| Status questions logged as requests | Rubric pasted inline instead of read from the library — the file is longer than what fits comfortably in a Compose |
| Owner DMs bouncing | `suggested_owner` is a display name, not an email — resolve via `Clients.OwnerEmail` |
| Cost climbing | Per-message Claude calls instead of one batched call (step 7) |
| Hash list stops working, no error | `seen-hashes` exceeded the multi-line text limit — the trim-to-500 is missing |
