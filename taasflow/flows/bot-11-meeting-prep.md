# Bot 11 · Meeting Prep

**Purpose** — walk into every client call already knowing what was decided, what
you promised, and what to say.
**Model** — `claude-opus-5`. Wide synthesis over five messy sources, low volume,
high stakes.
**Rubric** — `/Rubrics/meeting-prep.txt` · Output is **prose**, not JSON — one
Parse JSON only (the envelope).
**Wave** — 3. Build after Bot 7; it eats Bot 7's output.

Two flows, one shared core. Build **11b first** — it is instant, you control the
input, and you can iterate on the rubric in seconds instead of waiting 15 minutes
for a recurrence.

---

## 11b · Instant — "Prep me for…"

**Trigger** — Power Automate mobile button ("Manually trigger a flow") with one
input: **Text · Client**. Populate the dropdown by hand from the `Clients` list;
PA button inputs do not bind to a list dynamically.

Runs the shared core with the client name, and picks the client's **next**
external meeting from the calendar (or, if none, preps against the account state
generally — which is also useful the morning before a call you booked yourself).

## 11a · Recurrence — automatic

**Trigger** — Recurrence every 15 min, 07:00–20:00 Mon–Fri, Brasília.

1. **Outlook — Get calendar view of events (V3)**
   Start `@{utcNow()}` · End `@{addHours(utcNow(),2)}`
2. **Filter array `dueForPrep`** — events where:
   - `start` is between now+60min and now+75min
   - has an attendee off the internal domain
   - `isCancelled` is false
3. **Double-prep guard.** Per event, **SharePoint — Get items** on `AgentState`
   where `Title eq 'prep-done:@{item()?['id']}'`. If a row exists, skip.
   After prepping, **Add item** with that key and the run timestamp.

   The 15-minute cadence against a 15-minute window is deliberately overlapping —
   an event at the boundary can be caught twice. The AgentState key is the only
   thing stopping John getting the same brief twice, so build it before you build
   the Teams message.

   Housekeeping: a weekly cleanup deleting `prep-done:*` rows older than 7 days,
   or the list grows forever. One extra Recurrence flow, four actions.

---

## Shared core

### 1. Identify the client

**SharePoint — Get items** `Clients`, `Status eq 'active'`.

Match, in this order — stop at the first hit:
1. any attendee's domain against `Clients.Domains`
2. the event subject containing `Clients.Title`
3. (11b only) the button input, exact match

No match → skip silently for 11a; for 11b, DM back "No client matched — check
the Clients list." Never prep against a guess.

### 2. Pull the bundle

Five pulls, all filtered to the client. Run them in **parallel branches** — this
is the one place in the fleet where parallelism is both safe and worth it, since
they are all reads and the model waits for the slowest one anyway.

| Source | Action | Scope |
|---|---|---|
| Attio call notes | HTTP GET `api.attio.com/v2/notes`, filter to client record | last **2** |
| Emails | Outlook — Get emails (V3), Search Query = attendee addresses | 14 days |
| Teams channel | Entra HTTP `GET /v1.0/teams/{groupId}/channels/{channelId}/messages?$top=50` | 14 days |
| RAID | Excel — List rows `tblWorkplan`, `Client eq '<name>' and Status ne 'done'` | open only |
| Last report | SharePoint — Get files (properties only), folder `Reports/{client}`, order by Modified desc, top 1 → Get file content | newest |

**Slim everything with Select before it goes near the payload.** Opus at 25k
input tokens per prep, four preps a day, is ~$25/month. The same flow sending raw
email HTML instead of extracted text is four times that, for a worse brief.

For emails: `date`, `from`, `subject`, and body truncated to 600 chars.
For Teams: `date`, `from`, `text` truncated to 400 chars.

### 3. Claude call

Model `claude-opus-5`, max_tokens 1500, temperature 0.
System = `/Rubrics/meeting-prep.txt`. Payload per the rubric's INPUT block.

**Parse JSON once** — the envelope only. The brief is the string at
`body('Parse_envelope')?['content'][0]?['text']`.

### 4. Deliver

**Teams — Post message in a chat** → DM John.

```
📋 **Prep — @{outputs('clientName')}**
@{items('Apply_to_each')?['subject']} · @{formatDateTime(items('Apply_to_each')?['start'], 'HH:mm')}

@{body('Parse_envelope')?['content'][0]?['text']}
```

11a fires 60 minutes before. 11b fires immediately.

The rubric puts any **NOT DONE** promise above everything else, including above
LAST TIME. Do not reformat the model's output in the flow — no trimming, no
re-ordering, no "helpfully" moving the headings. That ordering is the entire
point of the bot.

### 5. Mark done + AgentLog

11a only: write the `prep-done:{eventId}` AgentState row **after** the Teams
message succeeds, never before.

---

## CATCH / FINALLY

Per `shared/02-try-catch.md`. If any of the five pulls fails, the brief should
still go out with the sources that worked. Wrap each pull in its own small scope
with **Configure run after → is successful, has failed** on the join, and pass an
empty array for anything that failed — plus a line in the payload noting which
source was unavailable, so the model can say "no call notes available" rather
than inventing continuity.

---

## Test plan

1. Build 11b. Run it against Highlander. Read the brief with the actual RAID
   board open beside it. The test that matters: is every NOT DONE item real, and
   is it at the top?
2. Deliberately mark a RAID row overdue and re-run. Confirm the warning line
   appears above LAST TIME.
3. Run it for a client with no Attio notes. Confirm it says "First recorded call
   with this client" rather than fabricating a previous meeting.
4. Only then build 11a, and run it for two days with the Teams DM pointed at
   yourself.

## Known failure modes

| Symptom | Cause |
|---|---|
| Same brief twice | `prep-done` key written before the Teams post, or not written at all |
| Brief invents a previous call | An empty `call_notes` array sent as `null` rather than `[]` |
| Cost 4× estimate | Raw HTML email bodies in the payload |
| Missed promises not flagged | RAID pull filtered to `Status eq 'open'`, excluding `blocked` and `in-progress` — use `ne 'done'` |
| Prep arrives after the meeting | Recurrence window and the 60–75 min filter disagreeing; check the trigger timezone is set on the trigger, not compensated by hand |

---

## Cost note

Bot 11 and Bot 13 are the two opus bots and together they are most of Book 2's
model spend. If the number needs to come down, **move Bot 11 to sonnet first** —
its rubric is the tightest in the book and its structure is fully prescribed, so
it has the least synthesis to do. Leave Bot 13 on opus.
