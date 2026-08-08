# Bot 15 · Workload Radar

**Purpose** — who's drowning, who has room, which deadlines are at risk. Visible
every Monday, not discovered every Thursday.
**Trigger** — Recurrence, Monday 08:15, Brasília (right after Bot 3's hygiene pass).
**Rubric** — `/Rubrics/workload.txt` · **Schema** — `schemas/bot15-workload.json`
**Wave** — 1. Mostly pure PA — build it second, right after Bot 17.

The maths is deterministic. The model gets the numbers and writes only the
judgement layer. Never let it count.

---

## TRY scope

### 1. Pull the work

**Excel — List rows** `tblWorkplan`, Top 5000 → **Filter array** `Status ne 'done'`.
**Excel — List rows** `tblCRM`, Top 5000 → keep rows with a `NextStep`.
**HTTP GET** Attio open tasks (`/v2/tasks?is_completed=false`), if you use them.

Normalise all three into one array with a **Select** producing
`{ owner, item, due, client, source }`. Attio owners are ids — map them to names
via a one-time lookup you keep in AgentState rather than calling the members
endpoint every Monday.

### 2. Get the owner list

Distinct owners from the normalised array:
```
@{union(body('Select_normalised'), body('Select_normalised'))}
```
does **not** dedupe objects. Instead **Select** just the owner strings, then
`union(x, x)` on that flat string array — which does.

Better: keep an explicit team list in AgentState (`team-members`) and iterate
that. Then someone with zero open items still shows up with a zero, which is the
whole point of a capacity view — an empty row is information.

### 3. Compute per owner — deterministic

For each owner, three **Filter array** actions over the normalised array:

| Metric | Filter |
|---|---|
| `open` | `owner` equals the owner |
| `due_this_week` | owner matches **and** `due` between today and `addDays(utcNow(),7)` |
| `overdue` | owner matches **and** `due` less than `startOfDay(utcNow())` **and** `due` not empty |

`nearest` — sort by due and take 3. PA has no sort action; either use an Office
Script, or accept insertion order and note it. Simplest reliable trick: build the
due dates as sortable `yyyy-MM-dd` strings, `union()` them into an array, and
`sort()` via an inline expression is unavailable — so use the **Excel connector's
`$orderby`** on the original pull instead. Sort once at the source and everything
downstream stays in order.

`team_totals` — sums across owners.

### 4. Compose the table — no model

The model must not do arithmetic. Build the markdown table in a Compose:

```
| Owner | Open | Due this week | Overdue |
|---|---|---|---|
@{join(select(variables('ownerStats'), concat('| ', item()['name'], ' | ', item()['open'], ' | ', item()['due_this_week'], ' | ', item()['overdue'], ' |')), '
')}
```

### 5. One small Claude call

Model `claude-sonnet-5`, max_tokens 800, temperature 0.
System = `/Rubrics/workload.txt`. Payload = `owners` + `team_totals`, nothing else.

Do **not** send the raw item list. The rubric only needs counts and the three
nearest deadlines per person; sending 300 RAID rows to get four sentences back is
the most avoidable cost in the fleet.

Parse JSON ×2 → `bot15-workload.json`.

### 6. Post to the team channel

**Teams — Post message in a chat or channel** → the team channel:

```
📊 **Workload — week of @{formatDateTime(utcNow(),'dd MMM')}**

@{outputs('Compose_table')}

@{join(select(body('Parse_bot15')?['callouts'], concat('• ', item()['line'])), '
')}
```

When `balanced` is true this renders as the table plus one line: "Balanced week —
no reallocation needed." That is a correct and common outcome, roughly half the
weeks. Resist the urge to make the bot say more on quiet weeks.

### 7. AgentLog

---

## Tone guard

This posts **publicly** to the team channel. The rubric enforces factual phrasing
("Ana has 9 items due against a team average of 4", never "Ana is overloaded
again"), but the flow should back that up: post the table **above** the callouts,
so everyone sees the same numbers before they see any interpretation.

If the team finds it uncomfortable in week one, the fix is not to delete the bot —
it is to check whether the numbers are right. They usually are, and that is the
uncomfortable part.

---

## CATCH / FINALLY

Per `shared/02-try-catch.md`. This runs once a week, so a failure is a whole week
of blindness — the Catch must actually alert, not just log.

---

## Test plan

1. Run with the Teams post disabled. Check the table against the RAID board by
   hand. If the numbers are wrong, fix the filters — never fix them by asking the
   model to reconcile.
2. Deliberately overload one person in test data. Confirm the callout names a
   specific item to move and a person who genuinely has capacity.
3. Balance the test data. Confirm you get exactly one line and no manufactured
   concern.
4. Add a person with open items but no due dates. Confirm the invisible-backlog
   signal fires.

## Known failure modes

| Symptom | Cause |
|---|---|
| Numbers disagree with the board | `Status ne 'done'` filter missing, or Excel Top Count defaulting to 256 rows |
| Model contradicts the table | Raw items sent alongside counts — send counts only |
| Work suggested to someone already overloaded | `owners` array missing the capacity numbers the rubric needs to check |
| Same three deadlines for everyone | `nearest` not filtered per owner |
| Empty table | Owner strings differing by case between Excel and the team list — `toLower()` both sides |
