# Bot 13 · Client Account Intelligence

**Purpose** — "give me everything happening with Highlander" — one command, one
page, any client, any time.
**Trigger** — Instant: PA mobile button with a client input. Optional second
trigger: Teams "When keywords are mentioned" (`status:`) in your own notes channel.
**Model** — `claude-opus-5`. Do **not** downgrade this one.
**Rubric** — `/Rubrics/account-intel.txt` · Output is **prose** — one Parse JSON.
**Wave** — 4, last. It is a pure reader, so the more of the fleet exists, the
better it is.

---

## Triggers

### 13a — mobile button
"Manually trigger a flow" with one **Text** input: `Client`.

### 13b — Teams keyword (optional)
Teams trigger "When keywords are mentioned", keyword `status:`, scoped to **your
own notes channel only**. Never scope it to a client channel — a client typing
"status:" would fire an internal intelligence brief, and the failure mode there
is not a bug, it is an incident.

Parse the client from the message: `@{trim(split(triggerBody()?['body']?['content'], 'status:')[1])}`

Match it against `Clients` and fail loudly to the same channel if there is no
match. Never guess.

---

## TRY scope

### 1. Resolve the client

**SharePoint — Get items** `Clients`, `Title eq '<input>'`.
No exact match → try `startswith`. Still nothing → post the list of valid client
names back to the requester and Terminate Succeeded. A wrong-client brief is
worse than no brief.

### 2. Pull everything — parallel branches

All reads, all filtered to the client. Thirty days, not fourteen — this bot is
answering "what is going on", which needs more history than a meeting prep.

| Source | How |
|---|---|
| RAID ×3 | Excel — List rows on `tblWorkplan`, `tblWeeklyRAID`, `tblCRM`, each filtered `Client eq '<name>'` (tblCRM on `Company`) |
| Emails 30d | Outlook — Get emails (V3), Search Query = the client's domains, top 100 |
| Teams 30d | Entra HTTP `GET /v1.0/teams/{groupId}/channels/{channelId}/messages?$top=100` |
| Attio record | HTTP GET the company record by `AttioRecordId` |
| Attio tasks | HTTP GET open tasks for that record |
| Attio call notes | HTTP GET notes, newest 3 |
| Files | Entra HTTP `POST /v1.0/search/query` |

**Graph search body:**
```json
{
  "requests": [{
    "entityTypes": ["driveItem"],
    "query": { "queryString": "@{items('client')?['Title']}" },
    "from": 0, "size": 15
  }]
}
```

### 3. Slim hard before the payload

This is the most expensive single call in Book 2 — ~25k input tokens on opus.
Slimming is not optional:

- Emails → `date`, `from`, `to`, `subject`, body truncated to **500 chars**.
  Strip HTML first. Drop anything where the sender is a no-reply address.
- Teams → `date`, `from`, `text` truncated to 300 chars.
- RAID → `item`, `owner`, `due`, `status`, `health` only.
- Files → `name`, `lastModified`, `webUrl` only.
- Call notes → date + full text. **Do not truncate these** — they are the highest
  signal-per-token input the bot gets.

Rough rule: if a field would not change a sentence in the output, it does not go
in the payload.

### 4. Claude call

Model `claude-opus-5`, max_tokens 2000, temperature 0.
System = `/Rubrics/account-intel.txt`. Payload per its INPUT block.

**Parse JSON once** — envelope only.

### 5. Deliver

**Teams — Post message in a chat** → DM the requester (13a: the flow runner;
13b: the message author, from the trigger).

```
🔎 **@{outputs('clientName')}** — as of @{convertFromUtc(utcNow(),'E. South America Standard Time','dd MMM HH:mm')}

@{body('Parse_envelope')?['content'][0]?['text']}
```

Teams truncates very long messages. At 400 words the brief fits comfortably; if
you ever raise the word limit in the rubric, check the message still renders
before assuming it does.

### 6. AgentLog

Log the client name in `Notes`. Over a couple of months this tells you which
accounts people actually worry about, which is its own useful signal.

---

## CATCH / FINALLY

Per `shared/02-try-catch.md`, and the same per-source resilience as Bot 11: each
pull in its own scope, failures pass an empty array plus a note in the payload
naming the unavailable source.

That note matters more here than anywhere else in the fleet. The rubric requires
distinguishing **"not happening"** from **"not in the data"** — if the Attio pull
failed and the payload says nothing about it, the model will honestly report an
account with no recent calls, and someone will act on that.

---

## Test plan

1. Run against your best-documented client. Read the RELATIONSHIP section first —
   every sentiment claim must carry a quote with a date. Claims without quotes
   mean the rubric is not landing and the whole section is guesswork.
2. Run against a client you know is quiet. Confirm STATE OF THE ACCOUNT says the
   signal is thin rather than inventing momentum.
3. Break the Attio pull on purpose. Confirm the brief says the call history was
   unavailable instead of reporting no calls.
4. Give the output to someone who has never touched the account and ask them to
   run tomorrow's call from it. Whatever they still have to ask you is what the
   rubric is missing.

## Known failure modes

| Symptom | Cause |
|---|---|
| Sentiment claims with no evidence | Emails truncated too aggressively, or `body` field empty |
| "No recent calls" when there were calls | A failed Attio pull passed as `[]` with no note in the payload |
| Brief cut off in Teams | Word limit raised past what Teams renders |
| Wrong client's data | `startswith` match hitting two clients — always check `length()` of the match before proceeding |
| Cost spike | Emails sent unslimmed; 100 full HTML bodies is ~10× the intended payload |
