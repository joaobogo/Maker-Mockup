# Bot 14 · Approval Manager

**Purpose** — nothing rots in "waiting for approval", internal or client-side.
**Trigger** — Recurrence, daily 09:00 Mon–Fri, Brasília.
**Rubric** — `/Rubrics/approval-nudge.txt` (thin) · **Schema** —
`schemas/bot14-approval-nudge.json`
**Wave** — 2.

Nearly all of this bot is deterministic. The model writes client-facing nudges
and nothing else.

---

## Prerequisite — the convention, announced first

This bot has no data source until the team creates one. Post this in the team
channel and pin it, **before** building the flow:

> Anything awaiting sign-off is a row in tblWorkplan with:
> **Status** = `awaiting-approval`
> **Owner** = the person we are waiting **ON** (not the requester)
> **Notes** = what it is + the link
> **Client** = the client, or `internal`

The Owner-is-the-approver inversion is the part people get wrong. Say it twice.
Add it to the tblWorkplan header row as a comment so it is visible at the point
of use, not only in a Teams post from three months ago.

No habit, no data, no bot. Do not build this flow the same day you announce it —
give it a week and see whether rows appear.

---

## TRY scope

### 1. Pull

**Excel — List rows present in a table**, `tblWorkplan`.
**Filter array** — `Status` equals `awaiting-approval`.

Use a Filter array rather than the Excel `$filter`; the connector's filtering on
a Choice-ish text column is unreliable and returning zero rows silently would
make this bot look like it is working when it is not.

### 2. Compute age — deterministic

**Select `aged`** over the filtered rows, adding:
```
age_days: @{div(sub(ticks(utcNow()), ticks(item()?['AddedAt'])), 864000000000)}
```

Also carry `requester` — which is **not** a column in the base spec. Two options:

- **Cheap:** parse it out of `AddedBy` when a bot created the row, and fall back
  to the account owner from the `Clients` list otherwise.
- **Right:** add a `Requester` column to tblWorkplan. Two minutes of work, and it
  makes the 3–6 day branch actually address the right person.

Do the right one. The cheap one DMs the account owner about rows they did not
raise, and they stop reading the DMs.

### 3. Split client-side from internal

**Condition** on each row: is the Owner (the approver) an internal person?

Match `Owner` against your team list. Internal → deterministic branches only.
Client-side → the model writes a nudge.

### 4. Deterministic branches — no model

**Age 0–2 days** → nothing. Not everything needs chasing on day one.

**Age 3–6 days** → **Teams — Post message in a chat**, DM the **requester**:
```
Still waiting on @{item()?['Owner']} for: @{item()?['Item']}
@{item()?['Notes']}
Nudge them, or reply "park" and I'll stop asking.
```
One DM per requester per day, batched — not one per item. Group with a
**Select** + **join** before sending.

**Age ≥7 days** → escalate into John's daily brief. **SharePoint — Update item**
on `AgentState` key `brief-extras`:

```
@{string(union(json(first(body('Get_brief_extras'))?['Value']), variables('escalations')))}
```

Bot 2 (Book 1) reads and **clears** this key each morning. Two rules make that
safe:
- Bot 14 **appends**, never overwrites — read, `union()`, write.
- Bot 2 clears it to `[]` after reading, in the same run.

If Bot 2 does not exist yet, point the escalation at a direct Teams DM to John
and leave a comment in the flow saying to switch it over later. An escalation
that writes to a key nobody reads is worse than no escalation.

### 5. Client-side nudges — the one model call

Only if there is at least one client-side row. Otherwise skip the call entirely —
most days there will be none, and this bot should cost roughly nothing.

Model `claude-sonnet-5`, max_tokens 1200, temperature 0.
System = `/Rubrics/approval-nudge.txt` + `\n\n` + `/Rubrics/_shared-voice.txt`.
Payload: the `items` array per the rubric's INPUT block.

The rubric groups by client and returns **one draft per client**, however many
items are waiting. That grouping is the whole value — five separate nudge emails
to the same person in one morning is how a helpful bot becomes an unsubscribe.

Parse JSON ×2 → `bot14-approval-nudge.json`.

### 6. Create the drafts

**Apply to each** over `drafts` — concurrency 1.

**Outlook HTTP** — `POST /v1.0/me/messages` with `isDraft: true`, `to` from the
draft, subject and HTML body from the draft, cc the account owner.
Then **move** to the `Chases` folder (same folder Bot 10 uses — one place to
review everything outbound-but-unsent).

Never send. These are drafts, same as Bot 10 and Bot 12.

### 7. AgentLog

`ItemsIn` = awaiting-approval rows, `ItemsOut` = drafts + DMs. Put the age
distribution in `Notes` — "0-2:4 3-6:2 7+:1". After a month that line tells you
whether approvals are actually moving faster, which is the only real measure of
whether this bot works.

---

## Friday rollup into Bot 12

No extra work, and no extra flow. Bot 12's BLOCKED — NEEDS YOU section already
reads `tblWorkplan` for the client; rows with `Status = awaiting-approval` and a
client-side Owner are exactly the definition of client-blocked. Confirm Bot 12's
RAID pull uses `Status ne 'done'` (not `Status eq 'open'`) and these rows flow in
automatically.

That is the whole integration: one filter operator. It is also the most common
place to get it wrong — `eq 'open'` looks correct and silently drops every
blocked and awaiting-approval row from every client report.

---

## Test plan

1. Create three test rows aged 1, 4 and 9 days (backdate `AddedAt`). Confirm:
   day-1 silent, day-4 DM to the requester, day-9 in `brief-extras`.
2. Create two client-side rows for the **same** client. Confirm exactly **one**
   draft, with both items bulleted.
3. Read that draft against `_shared-voice.txt`. Any "gentle reminder", any
   mention of how long it has been waiting, and the voice file is not reaching
   the model.
4. Run on a day with zero awaiting-approval rows. Confirm zero Claude calls and
   an AgentLog row saying so.

## Known failure modes

| Symptom | Cause |
|---|---|
| No rows ever found | The convention was never adopted — check with a human before debugging the flow |
| DMs going to the approver instead of the requester | The Owner inversion misunderstood; Owner is who we wait ON |
| Five emails to one client | `drafts` looped per item instead of per client — the grouping is the rubric's job, check the payload sends all items in one call |
| `brief-extras` growing forever | Bot 2 not clearing it, or Bot 14 overwriting instead of appending |
| Guilt-toned nudges | `_shared-voice.txt` not concatenated |
