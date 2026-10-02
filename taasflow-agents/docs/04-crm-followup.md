# BOT-04 · CRM Follow-Up

**PA + Claude · drafts only** · 08:30 Mon–Fri, Brasilia

Finds contacts whose NextTouch has arrived, reads the thread, drafts a
follow-up into a review folder, and never sends anything.

| | |
|---|---|
| Connections | Outlook · Teams · Excel · SharePoint · HTTP |
| Rubrics | `/Shared Documents/TaaSFlow-Agents/Rubrics/crm-followup.txt` + `/Shared Documents/TaaSFlow-Agents/Rubrics/voice.txt` |
| Model | `claude-sonnet-5` |

> **`voice.txt` must have Fabiana's 10 real emails pasted in before this bot
> goes live.** Ship it without them and every draft will read like a
> template, which is the one outcome that makes the bot worse than nothing.

---

## The safety property

This flow contains **no send action of any kind**. Not disabled, not
conditioned — absent. Drafts are created with a Graph POST to
`/me/messages`, which creates a message in the Drafts folder and sends
nothing.

Keep the Graph passthrough to `POST /me/messages` and `POST
/me/messages/{id}/move` only. The moment `/sendMail` or `/send` appears
anywhere in this flow, the review step becomes optional, and the whole
design was built around it not being optional.

Review the flow against this rule after every edit. It is easier to add a
send action by accident than you would think — the Outlook connector's
"Reply to email" action sends immediately, and it sits right next to the
actions you do want.

---

## Trigger

**Recurrence** — 1 Day, timezone `(UTC-03:00) Brasilia`, Mon–Fri, hour 8,
minute 30.

---

## Setup

In Outlook, create a mail folder named **`CRM-Followups`**. Drafts land
there so they are reviewable in one place instead of scattered through
Drafts.

Get its folder id once — run a one-off flow with
`GET https://graph.microsoft.com/v1.0/me/mailFolders?$top=100` and copy the
`id` for `CRM-Followups`. Store it in AgentState under
`crm-followups-folder-id`, or paste it into a Compose action. It does not
change.

---

## 1 · Due contacts

**Excel · List rows present in a table** → `tblCRM`, pagination on.

**Compose** `Today` → `convertFromUtc(utcNow(),'E. South America Standard Time','yyyy-MM-dd')`

**Filter array**:

```
@and(not(empty(trim(coalesce(item()?['NextTouch'], '')))),
     lessOrEquals(item()?['NextTouch'], outputs('Today')),
     not(contains(createArray('closed','lost','won'),
                  toLower(coalesce(item()?['Stage'], '')))),
     not(empty(trim(coalesce(item()?['Email'], '')))))
```

The last clause matters — a blank email address turns into a Graph 400 that
fails the whole run partway through the loop.

**Volume cap.** Add `take(body('Filter_due'), 15)`. Fifteen drafts is
already more than anyone reviews properly in one sitting; the rest reappear
tomorrow. An uncapped first run against a stale CRM will generate eighty
drafts and burn the bot's credibility on day one.

---

## 2 · Per contact — Apply to each, **concurrency 1**

### 2a · Thread context

**Office 365 Outlook · Get emails (V3)**

| Parameter | Value |
|---|---|
| Folder | `Inbox` |
| Search Query | `@{item()?['Email']}` |
| Top | 10 |

Repeat for `Sent Items`. Union both, sort oldest-first with a Select +
`sort()` on `receivedDateTime`.

The Search Query field uses Outlook's search syntax and matches the address
in any header, which is what you want. Do not use Filter Query here — `from`
filters exclude your own replies, and the thread is useless without them.

### 2b · Deterministic skips

Two **Condition** actions before any model call. Each false branch: update
`NextTouch` and log a skip; no draft.

**Skip — they replied after our last send.** Compute:

```
LastInbound  = max(receivedDateTime of direction 'in')
LastOutbound = max(sentDateTime of direction 'out')
```

```
@greater(outputs('LastInbound'), outputs('LastOutbound'))
```

→ true means the ball is in our court for a *reply*, not a follow-up. Push
`NextTouch` to `addDays(utcNow(), 5)` and skip.

**Skip — touched too recently.** Fewer than 3 business days since
`LastOutbound`:

```
@less(outputs('LastOutbound'), addDays(utcNow(), -3))
```

must be true to proceed. (Calendar days as an approximation; a true business-day
calculation needs a `dayOfWeek` branch and is rarely worth it here.)

### 2c · Claude call

Two rubric files, concatenated into the system prompt:

**SharePoint Get file content using path** × 2 — `/Shared Documents/TaaSFlow-Agents/Rubrics/crm-followup.txt`
and `/Shared Documents/TaaSFlow-Agents/Rubrics/voice.txt`. In the HTTP body:

```
"system": @{concat(body('Get_rubric'), '\n\n---\n\n', body('Get_voice'))}
```

`InputBundle` for this contact:

```json
{
  "today": "@{outputs('Today')}",
  "contact": {
    "name":      "@{item()?['Contact']}",
    "email":     "@{item()?['Email']}",
    "company":   "@{item()?['Company']}",
    "stage":     "@{item()?['Stage']}",
    "lastTouch": "@{item()?['LastTouch']}",
    "nextTouch": "@{item()?['NextTouch']}",
    "notes":     "@{item()?['Notes']}"
  },
  "thread": @{outputs('Shape_thread')}
}
```

`max_tokens` 1200 — the output is one short email.

**Parse JSON**:

```json
{
  "type": "object",
  "properties": {
    "subject":     {"type": "string"},
    "body":        {"type": "string"},
    "in_reply_to": {"type": "string"},
    "rationale":   {"type": "string"},
    "skip":        {"type": "string"}
  }
}
```

No `required` — the rubric returns *either* a draft *or* `{"skip": "..."}`,
and a required list makes one of the two shapes fail to parse.

### 2d · Branch on skip

**Condition**: `@empty(coalesce(body('Parse_draft')?['skip'], ''))`

False → append to a `Skipped` array variable with the reason, update
`NextTouch` to `addDays(utcNow(), 5)`, continue. A model skip is a result,
not an error.

### 2e · Create the draft

**Office 365 Outlook · Send an HTTP request**

```
Method: POST
Uri:    https://graph.microsoft.com/v1.0/me/messages
Headers: { "Content-Type": "application/json" }
Body:
{
  "subject": @{body('Parse_draft')?['subject']},
  "body": {
    "contentType": "Text",
    "content": @{body('Parse_draft')?['body']}
  },
  "toRecipients": [
    { "emailAddress": { "address": "@{item()?['Email']}" } }
  ]
}
```

`contentType: "Text"` — the rubric produces plain text with `\n` breaks.
Sending it as HTML collapses every line break and the draft arrives as one
paragraph.

Then move it:

```
POST https://graph.microsoft.com/v1.0/me/messages/@{body('Create_draft')?['id']}/move
Body: { "destinationId": "@{outputs('FollowupsFolderId')}" }
```

> `in_reply_to` is captured for the reviewer's benefit, not used by the
> flow. Creating a true in-thread reply means `POST
> /me/messages/{id}/createReply` then PATCHing the body — worth doing later,
> not worth blocking v1 on. Note the messageId in the draft body or just
> let Outlook's subject threading handle it.

### 2f · Update the row

**Excel · Update a row** → `tblCRM`, key column `RowID`:

| Column | Value |
|---|---|
| LastTouch | `@{outputs('Today')}` |
| NextTouch | *stage default — see below* |

Stage defaults via a **Switch** on `item()?['Stage']`:

| Stage | Next touch |
|---|---|
| New / Prospect | +3 days |
| Engaged | +5 days |
| Proposal sent | +4 days |
| Negotiation | +2 days |
| anything else | +7 days |

Setting `NextTouch` **before** a human reviews the draft is deliberate — the
bot has done its job for this contact today, and leaving the date unmoved
would regenerate the same draft tomorrow morning.

**Attio** — log the activity:

```
POST https://api.attio.com/v2/notes
Authorization: Bearer @{parameters('taas_AttioKey')}
```

with a short body noting the drafted follow-up. Optional in v1.

---

## 3 · Digest + log

**Teams · Post message in a chat with Flow bot** → Fabiana:

```
CRM follow-up · @{outputs('Today')}

@{length(variables('Drafted'))} drafted → Outlook / CRM-Followups
@{join(variables('Drafted'), ', ')}

@{length(variables('Skipped'))} skipped:
@{join(select(variables('Skipped'), concat('• ', item()?['name'], ' — ', item()?['reason'])), '
')}
```

The skip list is the more useful half. "They asked us to wait until October"
is information Fabiana wants; a draft she has to delete is work.

**AgentLog** row: Bot `BOT-04`, Status `ok`, Summary `drafted N, skipped M`.
