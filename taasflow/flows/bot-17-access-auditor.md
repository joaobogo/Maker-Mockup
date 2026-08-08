# Bot 17 · Access Auditor

**Purpose** — you always know what access you hold per client and what's missing,
before it blocks work rather than during.
**Trigger** — Recurrence, Wednesday 09:00 weekly, Brasília.
**Rubric** — `/Rubrics/access-chase.txt` · **Schema** — `schemas/bot17-access-chase.json`
**Wave** — 1. **Build this one first.**

---

## Why this is the first flow you build

Weekly (one run to debug, not forty-eight). No cursor. No dedupe. One Claude
call. Output lands in Drafts, where a bad result is invisible to everyone but
you. It touches every piece of shared machinery — the rubric library, the Claude
HTTP action, both Parse JSONs, the Try/Catch scopes, AgentLog — and none of the
hard parts.

Get this right and Bots 15, 14, 10 and 12 are largely copy-paste. Start with Bot
9 instead and you will debug a per-email trigger, a cost model, and the Claude
action all at once.

---

## Prerequisite — seed the list

`ClientAccess` is provisioned by the script but starts empty for existing
clients. Bot 16 seeds it for new ones.

**Backfill by hand, once, ~20 minutes.** One row per client per asset from
AgentState `access-standard-assets`, Status honestly set:
`granted` / `pending` / `lost` / `unverified`.

Be honest in the backfill. Marking everything `granted` because it probably is
makes the bot useless in exactly the cases it exists for. If you are not sure,
that is `unverified` — which is a real status with a real, cheap chase.

---

## TRY scope

### 1. Pull the gaps

**SharePoint — Get items** `ClientAccess`, Top 5000.

**Filter array `gaps`**:
```
@{or(
   not(equals(item()?['AccessStatus']?['Value'], 'granted')),
   less(item()?['LastVerified'], addDays(utcNow(),-30))
)}
```

Note `?['AccessStatus']?['Value']` — SharePoint Choice columns come back as an
object, not a string. Comparing the object to `'granted'` silently matches
nothing, and you get a chase email for every client on the list. This is the
single most common bug in this flow.

Empty `LastVerified` sorts as older than any date in PA, so never-verified rows
are included automatically. That is correct.

### 2. Exit quietly

`length(gaps)` equals `0` → AgentLog, Terminate Succeeded. Rare, and worth
celebrating when it happens.

### 3. Resolve contacts

**SharePoint — Get items** `Clients`. **Select** a lookup of
`Title → ContactEmail, MainContact`.

Join it onto the gaps so each gap carries `contact_name` and `contact_email`.
Gaps whose client has no contact email still go to the model — the rubric emits
them into `matrix` with `draft_ready: false` and the reason, so they show up in
John's digest instead of vanishing.

### 4. Claude call

Model `claude-sonnet-5`, max_tokens 2500, temperature 0.
System = `/Rubrics/access-chase.txt` + `\n\n` + `/Rubrics/_shared-voice.txt`.

Payload:
```json
{
  "our_emails": <the parsed AgentState our-access-emails object>,
  "gaps": [ {"client":"","contact_name":"","contact_email":"","asset":"",
             "status":"","last_verified":"","notes":""} ]
}
```

`our_emails` comes from AgentState so the grant instructions name real addresses.
Hard-coding them in the rubric means editing the rubric when an address changes,
and the rubric is the thing you least want to touch.

**Send every gap in one call.** The grouping-by-client rule only works if the
model can see all of a client's gaps at once — that is the entire point of the
bot, and per-client calls would defeat it while costing more.

Parse JSON ×2 → `bot17-access-chase.json`.

### 5. Create one draft per client

**Apply to each** over `drafts` — concurrency 1.

**Outlook HTTP** — `POST /v1.0/me/messages`:
```json
{
  "subject": "@{items('Apply_to_each')?['subject']}",
  "body": { "contentType": "HTML",
            "content": "@{replace(items('Apply_to_each')?['body'], '\n', '<br>')}" },
  "toRecipients": [ { "emailAddress": { "address": "@{items('Apply_to_each')?['to']}" } } ],
  "isDraft": true
}
```

Move to the `Chases` folder — same folder as Bots 10 and 14. One place, reviewed
once a day.

### 6. Teams digest to John

**Teams — Post message in a chat** → DM John:

```
🔑 **Access audit — @{formatDateTime(utcNow(),'dd MMM')}**

@{join(select(body('Parse_bot17')?['matrix'], concat(
  '**', item()['client'], '** — ',
  if(empty(item()['missing']), 'nothing missing', concat('missing: ', join(item()['missing'], ', '))),
  if(empty(item()['unverified']), '', concat(' · unverified: ', join(item()['unverified'], ', '))),
  if(item()['draft_ready'], ' · ✉️ draft ready', ' · ⚠️ no draft')
)), '
')}

@{length(body('Parse_bot17')?['drafts'])} drafts in the Chases folder.
```

The matrix covers every client in `gaps`, including ones with no draft. A client
appearing with ⚠️ is a ten-second fix (add the contact email) that would otherwise
be invisible forever.

### 7. AgentLog

---

## The team habit

Announce it once, alongside Bot 14's convention:

> When access is granted or lost, update the row in **ClientAccess**. Ten seconds.

That habit is why the LSA-under-a-personal-Gmail situation can never silently
repeat. The bot cannot discover access it was never told about — it audits the
list, not the accounts themselves. A list nobody updates produces a confident
weekly report about a fiction.

Realistic reinforcement: the Wednesday digest naming a client as `unverified` is
the nudge. If a status is wrong, the person who sees it wrong is the person who
fixes it — which is why the digest lists every client, not only the broken ones.

---

## CATCH / FINALLY

Per `shared/02-try-catch.md`.

**Break it on purpose the first time.** Rename the rubric file, run, and confirm:
the Catch fires, `#bot-alerts` gets a message naming the failed action, the run
shows red, and an AgentLog row exists with Status `failed`. This is the test that
validates the pattern you will copy into ten more flows — do it here, once,
properly.

---

## Test plan

1. Seed five deliberately mixed rows for one client: two `pending`, one `lost`,
   one `unverified`, one `granted` and recent.
2. Run with draft creation disabled. Confirm **one** draft object for that
   client, with four bullets — the `granted` row must not appear.
3. Read the bullets. Every one must have an exact click path and a real email
   address. Any bullet a non-technical person could not follow on their own is a
   failed bullet, and it is a rubric fix, not a flow fix.
4. Confirm the `lost` row reads neutrally — no blame, no speculation about who
   removed it.
5. Enable drafts. Send one to yourself and read it as the client would.

## Known failure modes

| Symptom | Cause |
|---|---|
| Every client chased every week | Choice column compared as a string — use `?['AccessStatus']?['Value']` |
| Five emails to one client | Gaps sent in per-client calls instead of one batch |
| Grant paths name the wrong address | `our_emails` not read from AgentState |
| A client never appears at all | No `ClientAccess` rows — backfilled clients missed, or Bot 16 did not seed |
| Drafts unsent for weeks | Nobody opens the `Chases` folder — put it in the daily brief |
