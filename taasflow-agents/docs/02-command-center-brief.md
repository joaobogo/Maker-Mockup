# BOT-02 · Command Center Brief

**PA + Claude (opus)** · 07:30 Mon–Fri, Brasilia · **read-only**

Diffs overnight traffic against the RAID workbook and posts a ≤250-word
brief to Teams before the day starts.

| | |
|---|---|
| Connections | Outlook · Teams · Excel · SharePoint · Office 365 Groups · HTTP |
| Rubric | `/Shared Documents/TaaSFlow-Agents/Rubrics/command-center.txt` |
| Model | `claude-opus-5` |
| Writes | nothing except one AgentLog row |

> This is the flow to build second. It is the simplest of the yellow bots —
> read six sources, concatenate, one model call, one Teams post, no writes,
> no state, no dedupe — and it is the one that proves the F3 pattern works.

---

## Trigger

**Recurrence** — interval 1 Day, timezone `(UTC-03:00) Brasilia`, on
Mon–Fri, at hour 7, minute 30.

**Plus a manual trigger.** Build a second copy of the flow with a **Manually
trigger a flow** trigger, named `BOT-02m Brief (on demand)`. It shows up as
a button in the Power Automate mobile app, which is how you get the brief
again at 14:00 on a bad day. Both flows share the same rubric file, so they
never drift.

---

## Window

**Initialize variable** `Since` (String):

```
@{concat(convertFromUtc(addDays(utcNow(), -1), 'E. South America Standard Time', 'yyyy-MM-dd'), 'T18:00:00')}
```

Monday's run reaches back to Friday 18:00, not Sunday — the weekend is
genuinely quiet, and the extra window catches Friday-evening client mail
that would otherwise be three days stale by the time it surfaces. Special-case
it with a Condition on
`equals(dayOfWeek(utcNow()), 1)` → `addDays(utcNow(), -3)`.

---

## 1 · Calendar

**Office 365 Outlook · Get calendar view of events (V3)**

| Parameter | Value |
|---|---|
| Calendar Id | `Calendar` |
| Start Time | `@{convertFromUtc(utcNow(),'E. South America Standard Time','yyyy-MM-dd')}T00:00:00` |
| End Time | `@{convertFromUtc(utcNow(),'E. South America Standard Time','yyyy-MM-dd')}T23:59:59` |

Use the *calendar view* action, not *Get events* — it expands recurring
meetings into today's actual instances. `Get events` returns the recurrence
master and your brief will list a standup that was cancelled in March.

**Select** down to `subject`, `start`, `end`, `attendees` (names only),
`location`.

---

## 2 · Mail

**Get emails (V3)** — Inbox, top 50,

```
Filter Query: receivedDateTime ge @{variables('Since')}
```

**Filter array** to what deserves attention:

```
@or(equals(item()?['isRead'], false), equals(item()?['flag']?['flagStatus'], 'flagged'))
```

Shape with a Select as in Bot 1 — `from`, `subject`, `received`,
`bodyPreview` truncated to 600 chars, plus `isRead` and `flagged` so the
rubric can weight them.

---

## 3 · Teams

Same Graph pattern as [Bot 1 step 3b](01-raid-updater.md#3b--chats-add-after-v1-runs-clean),
filtered on `variables('Since')` instead of the cursor.

For the brief, chats matter more than channels — decisions and asks land in
DMs. If you are building this before Bot 1, do the chats path here and reuse
it there.

---

## 4 · Slack — optional, skip in v1

The Slack connector is premium and separately licensed. Either:

- **Slack connector** → *Search messages*, query `@john after:yesterday`, or
- **HTTP** → `POST https://slack.com/api/search.messages` with a user token
  in the `Authorization: Bearer` header.

Ship v1 without it. Add it only if things genuinely get decided in Slack.
An empty array here changes nothing about the rest of the flow.

---

## 5 · Attio

**HTTP**

```
GET https://api.attio.com/v2/tasks?limit=50
Authorization: Bearer @{parameters('taas_AttioKey')}
```

**Filter array** to open tasks due today or earlier:

```
@and(equals(item()?['is_completed'], false),
     lessOrEquals(item()?['deadline_at'], utcNow()))
```

---

## 6 · The RAID workbook

**List rows present in a table** × 3, pagination on, threshold 5000.

This is the ingredient that makes the output a diff against the plan rather
than an inbox summary. Without it you have built a worse version of Outlook's
own daily digest. If you cut anything from this flow for speed, do not cut
this.

---

## 7 · Claude call

Per [F3](00-foundation.md#f3--the-reusable-claude-action) — rubric
`/Shared Documents/TaaSFlow-Agents/Rubrics/command-center.txt`, **model `claude-opus-5`**, `max_tokens` 1500.

`InputBundle`:

```json
{
  "now": "@{convertFromUtc(utcNow(),'E. South America Standard Time','yyyy-MM-dd HH:mm')}",
  "calendar": @{body('Shape_calendar')},
  "email":    @{take(body('Shape_email'), 60)},
  "teams":    @{take(variables('TeamsMessages'), 60)},
  "attio":    @{body('Filter_attio_tasks')},
  "raid": {
    "tblWorkplan":   @{body('List_workplan')?['value']},
    "tblWeeklyRAID": @{body('List_weekly')?['value']},
    "tblCRM":        @{body('List_crm')?['value']}
  }
}
```

**No second Parse JSON.** The output is prose in a fixed skeleton. Take
`@body('Parse_response')?['content'][0]['text']` straight to Teams.

Opus is the right call here and only here: this is one run a day, ~15k
tokens in, ~350 out. Cents. The judgement about which two things actually
matter this morning is the entire value of the bot.

---

## 8 · Post + log

**Teams · Post message in a chat with Flow bot** → `@parameters('taas_JohnUpn')`,
message = the model text verbatim.

Do not wrap it in "Good morning!" or a header. The rubric already produced
the exact intended shape, and anything the flow adds is noise the rubric
cannot control.

**AgentLog** row: Bot `BOT-02`, Status `ok`, Summary = first 200 chars of
the brief. Logging the content means that when John says "the brief was
wrong on Tuesday" you can actually go and look.

---

## Keep it read-only

The flow contains no Excel write action, no send-mail action, no Attio
POST/PATCH. Not because writes would be hard, but because the brief is
trusted precisely as far as it is inert. The moment it can act, reading it
means auditing it.

If you later want it to do something, build that as a separate bot with its
own name in the AgentLog. Never add a write to this flow.
