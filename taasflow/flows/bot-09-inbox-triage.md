# Bot 9 · Inbox Triage

**Purpose** — every inbound email tagged, urgent ones pushed, reply drafts pre-written.
**Trigger** — Outlook "When a new email arrives (V3)", Inbox, include attachments **No**.
**Rubric** — `/Rubrics/inbox-triage.txt` · **Schema** — `schemas/bot09-inbox-triage.json`
**Model** — `claude-haiku-4-5-20251001`. Per-email volume wants the cheap model.
**Wave** — 2. This is the highest-volume flow in the fleet. Build the gate first.

---

## Prerequisites

1. **Outlook colour categories** — create all seven, once, by hand:
   `CLIENT_ACTION` `LEAD` `APPROVAL` `WAITING` `URGENT` `INTERNAL` `FYI`
   A PATCH naming a category that does not exist silently does nothing.
2. **AgentState `triage-mute`** and **`internal-domains`** seeded.
3. Decide now that this flow **runs per email**. At 200 emails/day the gate is
   not an optimisation, it is the entire cost model.

---

## Step 1 — the cheap gate, before any model call

Nothing here costs a token. This kills ~60% of volume for free.

**Get the mute lists once** (two SharePoint Get items, or one with
`Title eq 'triage-mute' or Title eq 'internal-domains'`).

**Condition A — internal and unremarkable:**
```
and(
  contains(split(outputs('internalDomains'), ','), last(split(triggerOutputs()?['body/from'], '@'))),
  equals(triggerOutputs()?['body/importance'], 'Normal'),
  not(triggerOutputs()?['body/isReadReceiptRequested'])
)
```
→ **Terminate Succeeded**. No category, no log row. Internal mail is Bot 1's job.

**Condition B — muted sender:**
```
greater(length(filter(split(outputs('triageMute'), ','), contains(toLower(triggerOutputs()?['body/from']), trim(item())))), 0)
```
→ **Outlook HTTP**: `PATCH /v1.0/me/messages/@{triggerOutputs()?['body/id']}`
body `{"categories":["FYI"]}` → **Terminate Succeeded**.

**Condition C — automated mail:** subject starts with `Automatic reply:`,
`Undeliverable:`, `Out of Office`, or the body contains `unsubscribe` **and** the
sender is not a known client domain → category `FYI`, terminate.

> Review `triage-mute` weekly. Every newsletter that reaches the model is money.
> The AgentLog gives you the numbers: if `TokensIn` per day is climbing while
> your inbox volume is flat, the gate list has gone stale.

---

## Step 2 — Claude call

Model `claude-haiku-4-5-20251001`, max_tokens 1200, temperature 0.
System = `/Rubrics/inbox-triage.txt`.

Payload:
```json
{
  "from": "...", "from_name": "...", "to": [...], "cc": [...],
  "subject": "...", "received": "...",
  "body": "<first 2000 chars, plain text>",
  "has_attachments": false,
  "clients": [ {"name":"","domains":[""],"owner":""} ],
  "me": {"name":"John","email":"john@taasflow.com"}
}
```

**Body truncation** — the trigger gives HTML. Strip and cut:
```
@{substring(replace(replace(triggerOutputs()?['body/bodyPreview'], '\n', ' '), '\r', ''), 0, min(2000, length(triggerOutputs()?['body/bodyPreview'])))}
```
`bodyPreview` caps around 255 chars, which is often too little. For the full
body use `triggerOutputs()?['body/body']` with an **HTML to text** action first,
then truncate. Do not send raw HTML — it is mostly markup, and you pay for it.

**Cache the `clients` block.** It is identical on every call and it is the
largest part of the payload. Add `"cache_control": {"type": "ephemeral"}` to the
system block and put the client map in the system prompt rather than the user
turn. At per-email volume this is the single biggest cost lever after the gate.

Parse JSON ×2 → `bot09-inbox-triage.json`.

---

## Step 3 — apply the category

**Outlook HTTP — Send an HTTP request** (Office 365 Outlook connector, standard):
```
PATCH  /v1.0/me/messages/@{triggerOutputs()?['body/id']}
Body   {"categories":["@{body('Parse_bot09')?['category']}"]}
```

This **replaces** existing categories. If you want to preserve manual ones, GET
the message first and `union()` the arrays. v1 does not bother.

---

## Step 4 — route

**Switch** on `@{body('Parse_bot09')?['category']}`.

**URGENT** — Teams "Post message in a chat" → DM John, immediately:
```
🔴 URGENT — @{triggerOutputs()?['body/from']}
**@{triggerOutputs()?['body/subject']}**
@{body('Parse_bot09')?['reason']}
```
Nothing else. No draft, no task row. Urgent means a human looks now.

**LEAD** — HTTP POST to Bot 23's intake trigger URL (Book 3). Until Bot 23
exists, DM John and add a `tblCRM` row with Stage `new`. Do not let leads queue
in a digest.

**APPROVAL / CLIENT_ACTION** — fall through to step 5.

**WAITING / INTERNAL / FYI** — category only. No notification. This is most mail
and it should be silent.

---

## Step 5 — the draft

**Condition** — `@{body('Parse_bot09')?['needs_draft']}` is equal to `true`.

1. **Outlook HTTP**:
   `POST /v1.0/me/messages/@{triggerOutputs()?['body/id']}/createReply`
   (empty body) → returns the new draft, in-thread. Parse its `id`.
2. **Outlook HTTP**:
   ```
   PATCH  /v1.0/me/messages/@{body('Create_reply')?['id']}
   Body   {"body":{"contentType":"HTML","content":"@{replace(body('Parse_bot09')?['draft'], '\n', '<br>')}"}}
   ```

The draft lands in Drafts, on the thread, with the quoted history intact. Nobody
sends anything automatically — the human opens Drafts and hits send, or deletes it.

> **Escape the draft before it goes into JSON.** A draft containing a double
> quote breaks the PATCH body. Wrap with `string()` or build the body with a
> `json()` expression rather than string concatenation.

---

## Step 6 — the task

**Condition** — `@{empty(body('Parse_bot09')?['task'])}` is equal to `false`.
→ **Excel — Add a row**, `tblWorkplan`: Item, Owner, Due from the task object,
Client from `body('Parse_bot09')?['client']`, Status `open`,
AddedBy `inbox-triage`, Priority `normal`, Source = the message webLink.

These are the low-confidence path by design. Review them weekly; if most are
junk, tighten the rubric's task rule rather than deleting rows forever.

---

## CATCH / FINALLY

Per `shared/02-try-catch.md`, with the same **alert throttle** as Bot 8 — a
broken trigger here would post hundreds of alerts in an afternoon.

AgentLog: one row per email is a lot of rows. Log **only** failures and URGENT
classifications, plus one daily rollup row. Otherwise the log becomes the
expensive part.

---

## Test plan

1. **Gate first, model never.** Build steps 1 and 3 only. Run for a full day with
   no Claude call and no routing. Confirm the gate is killing the volume you
   expect and that nothing important is being muted. Read the run history.
2. Add the model call, but route **everything** to a DM to yourself instead of
   applying categories. Run for two days. Count the URGENTs — if there are more
   than 2/day, the rubric is miscalibrated and you tighten it now, before John
   ever sees a ping.
3. Enable categories. Leave drafting off for another two days.
4. Enable drafting last. Read the first ten drafts in full before you trust one.

## Known failure modes

| Symptom | Cause |
|---|---|
| PATCH returns 200 but no category appears | The category does not exist in Outlook — create the seven by hand |
| Cost 5× the estimate | Gate not filtering, or full HTML bodies being sent |
| Too many URGENTs | Rubric calibration section not reaching the model, or `clients` map empty so everything looks external |
| Drafts empty or malformed | Unescaped quotes/newlines in the PATCH body |
| Flow throttled / turned off by PA | Per-email trigger at high volume hitting the action limit — this is why the gate terminates early rather than branching |
