# TaaSFlow Agents — Part 1

Foundation plus the Core Six, from *TaaSFlow PA Build Book, Part 1 of 2*.

Bots 1–6 of the 25-agent fleet, as Power Automate flows: RAID Updater,
Command Center Brief, Weekly RAID Review, CRM Follow-Up, RAID ⇄ Attio Sync,
DNS Sentinel.

```
taasflow-agents/
├── rubrics/        the prompts — upload to SharePoint /Rubrics
├── docs/           click-by-click build guides, one per bot
└── solution/       importable Power Automate solution package
    ├── build.py    generates src/ and dist/*.zip
    ├── lint.py     static checks over the generated definitions
    ├── src/        unpacked solution (diffable in git)
    └── dist/       TaaSFlowAgents_1_0_0_0.zip  ← import this
```

---

## Current state

| | |
|---|---|
| ✅ | **Rubrics live in SharePoint** — all six, at `FlowGroup/Shared Documents/TaaSFlow-Agents/Rubrics/`, plus the `backups` folder. Flow definitions point at them. |
| ✅ | **Ten flow definitions built and linted** — `solution/dist/TaaSFlowAgents_1_0_0_0.zip` |
| ⬜ | **Workbook tables** — `tblWorkplan` / `tblWeeklyRAID` / `tblCRM` + `RowID`, `AttioID`, `Health` |
| ⬜ | **Solution, connections, three lists, environment variables** — [F1](docs/00-foundation.md#f1--environment--connections), [F2.3–F2.6](docs/00-foundation.md#f23-the-agentstate-list----you) |
| ⬜ | **Import the zip, fill placeholders, turn on Bot 6** |

Set `taas_SiteUrl` to:

```
https://netorgft20277289.sharepoint.com/sites/FlowGroup
```

The rubrics went into the existing FlowGroup site rather than a dedicated
`TaaSFlow-Agents` site, because creating sites needs a browser and this
needed none. Moving them later is a drag-and-drop, one environment-variable
edit, and `RUBRIC_ROOT` in `build.py`.

---

## Read this before you import

**The zip is an accelerator, not a finished install.** It gives you the
skeleton of all ten flows — triggers on the right schedules in the right
timezone, Try/Catch/Terminate wiring, the Claude HTTP calls with their
timeouts and retry policies, every expression, every Parse JSON schema,
concurrency-1 on every write loop. That is the tedious 80%, and it is
correct.

What it cannot contain:

- **Tenant-specific ids.** Your OneDrive drive id, your team and channel
  ids, the `CRM-Followups` folder id. These are marked `REPLACE_*` and
  `lint.py` lists every one of them.
- **Verified connector parameter names.** The operation ids and parameters
  in `build.py` are the standard ones, but Microsoft revises connector
  swaggers without notice. If an action opens in the designer with an empty
  or complaining field, re-pick the value from the dropdown — that rewrites
  the parameter correctly and everything around it survives.

`docs/` is the fallback and the reference. If a generated action will not
behave, delete it and build that one action by hand from the bot's doc. The
docs are the authority; the zip is a head start.

---

## Order of work

**1 · Foundation** — [`docs/00-foundation.md`](docs/00-foundation.md), about
half a day. Solution, connections, SharePoint lists, environment variables,
Excel named tables. Everything below assumes it is done.

The environment variables in F2.6 must exist **before** you import. An
import that cannot resolve a parameter reference lands the flow in a broken
state you then have to repair action by action.

**2 · Import** — see below.

**3 · Turn flows on one at a time**, in this order:

| Order | Bot | Why here |
|---|---|---|
| 1 | **BOT-06 DNS Sentinel** + 06b | No model call, no Excel, no state to corrupt. Proves SharePoint state and the Teams alert path. Pays for itself the first time it fires. |
| 2 | **BOT-02 Command Center Brief** | Simplest yellow bot: read six sources, one call, one post, zero writes. Proves the F3 Claude pattern. |
| 3 | **BOT-03 Weekly RAID Review** | Deterministic filters plus one call. Read-mostly. |
| 4 | **BOT-01 RAID Updater** + 01b | The flagship, and the first one that writes to the workbook. |
| 5 | **BOT-04 CRM Follow-Up** | Needs `voice.txt` filled in first. |
| 6 | **BOT-05 RAID ⇄ Attio Sync** + 05b | Week 2. Two-way writes; run it against a copy of the workbook for three nights. |

BOT-02m can go on whenever BOT-02 is working — it is the same flow with a
button trigger.

Every flow imports **off** (`StateCode 0`). That is deliberate — turning on
all ten at once means ten simultaneous first runs against unverified
placeholders.

---

## Importing the solution

1. Confirm the environment variables from F2.6 exist in the `TaaSFlow
   Agents` solution.
2. `make.powerautomate.com` → **Solutions** → **Import solution** →
   `solution/dist/TaaSFlowAgents_1_0_0_0.zip`.
3. Bind each connection when prompted. They should all already exist from F1.2.
4. Open each flow and clear its placeholders:

   ```
   cd solution && python3 lint.py     # lists every REPLACE_ by flow
   ```

   | Placeholder | What it is |
   |---|---|
   | `REPLACE_DRIVE_ID` | OneDrive/SharePoint drive holding the RAID workbook — re-pick the file in any Excel action and it fills in |
   | `REPLACE_TEAM_ID` / `REPLACE_CHANNEL_ID` | your team channel for Bot 1 ingestion and Bot 3's report |
   | `REPLACE_CRM_FOLLOWUPS_FOLDER_ID` | the Outlook folder id, per [`docs/04`](docs/04-crm-followup.md#setup) |
   | `REPLACE_fabiana@…`, `REPLACE_kaio@…` | real UPNs in Bot 3's `OwnerMap` and Bot 4's digest |
   | `REPLACE_SLACK_BOT_TOKEN` | Slack bot token in Bot 6, or delete the `Alert_slack` action |

5. Upload `rubrics/*.txt` to the SharePoint `Rubrics` library.
6. Turn on Bot 6. Watch one run. Then the next bot.

### Rebuilding

```bash
cd solution
python3 build.py && python3 lint.py
```

GUIDs are derived deterministically from flow names, so rebuilding produces
the same solution and git diffs stay readable. Re-importing a rebuilt zip
updates the flows you already have rather than orphaning them — but it also
**overwrites designer edits**, so once you start editing in the designer,
export from Power Automate rather than rebuilding here.

---

## What each piece is

### `rubrics/`

One file per bot. Editing a bot's behaviour means editing a text file and
saving it to SharePoint — no flow surgery, no re-import, no downtime. The
flows read them at runtime.

| File | Bot |
|---|---|
| `raid-updater.txt` | 1 — extraction, dedupe, owner and date resolution |
| `command-center.txt` | 2 — the briefing skeleton and what leads it |
| `raid-review.txt` | 3 — consequence ranking, report and per-owner DMs |
| `crm-followup.txt` | 4 — when to write, when to skip, what a draft contains |
| `voice.txt` | 4 — house style |
| `raid-attio-sync.txt` | 5 — matching, creating, and when to ask instead |

> **These are drafts written from the build book's specs, not the original
> SKILL text.** They are specific and complete enough to run, and the
> failure modes each bot actually has are written into them. If you have the
> six instruction docs the build book refers to, replace these with that
> text — the flows do not care which is in the file.
>
> **`voice.txt` ships deliberately incomplete.** It needs 10 of Fabiana's
> real sent emails pasted in before Bot 4 goes live. Ten real samples beat
> any amount of rule-writing, and without them every draft reads like a
> template — the one outcome that makes Bot 4 worse than nothing.

### `docs/`

Per-bot build guides: exact action names, every parameter, every expression,
the settings that matter (pagination, concurrency, retry policy, timeouts),
and the failure modes with their fixes.

[00 Foundation](docs/00-foundation.md) ·
[01 RAID Updater](docs/01-raid-updater.md) ·
[02 Command Center Brief](docs/02-command-center-brief.md) ·
[03 Weekly RAID Review](docs/03-weekly-raid-review.md) ·
[04 CRM Follow-Up](docs/04-crm-followup.md) ·
[05 RAID ⇄ Attio Sync](docs/05-raid-attio-sync.md) ·
[06 DNS Sentinel](docs/06-dns-sentinel.md)

### `solution/`

`build.py` is the source of truth for the flow definitions — the JSON in
`src/` is generated, so fix things in `build.py` and rebuild rather than
editing JSON by hand.

`lint.py` catches what survives a successful import and only shows up as a
red run three days later: `runAfter` pointing at a non-sibling, `body('X')`
naming an action that does not exist, `variables('X')` with no
`InitializeVariable`, duplicate metadata ids. It does not validate connector
operation ids — only Power Automate can, at import time.

---

## The ten flows

| Flow | Trigger |
|---|---|
| BOT-01 RAID Updater | every 2h, 08–18, Mon–Fri |
| BOT-01b Commit | button — `commit 1,3` handler |
| BOT-02 Command Center Brief | 07:30 Mon–Fri |
| BOT-02m Brief on demand | button — same actions, same rubric |
| BOT-03 Weekly RAID Review | Monday 08:00 |
| BOT-04 CRM Follow-Up | 08:30 Mon–Fri |
| BOT-05 RAID ⇄ Attio Sync | daily 23:00 |
| BOT-05b Sync Commit | button — approves queued `ask` items |
| BOT-06 DNS Sentinel | every 30 min |
| BOT-06b Accept DNS Baseline | button — one tap after an intentional change |

All Brasilia time, set in the trigger. No UTC arithmetic anywhere.

### One deliberate deviation from the build book

The book has John replying `commit 1,3` in the Flow bot thread. The two
commit flows use a **button with a text input** instead.

Teams' *When a new chat message is added* trigger does not reliably fire on
replies in the Flow bot conversation, and a commit flow that silently never
runs loses the queued items with no error anywhere — the worst available
failure mode. The button works from the same phone in the same moment, with
no chat-id plumbing, and it matches BOT-06b which the book already specs as a
mobile button.

If you confirm the chat trigger fires in your tenant, swapping it in is a
two-minute change and nothing below the trigger moves.
[Details](docs/01-raid-updater.md#bot-01b--commit).

---

## Design rules these flows keep

**Bot 2 never writes.** No Excel write, no send-mail, no Attio POST. The
brief is trusted exactly as far as it is inert; the moment it can act,
reading it means auditing it. If you want it to do something, that is a
different bot with its own name in the AgentLog.

**Bot 4 cannot send.** Not disabled, not conditioned — there is no send
action in the flow. Drafts are created with `POST /me/messages`, which
creates a message in Drafts and sends nothing. Re-check this after every
edit: the Outlook connector's *Reply to email* action sends immediately and
sits right next to the actions you do want.

**Cursors advance only on success.** A failed run that moves the cursor
loses that window of communication permanently, and nobody notices until a
commitment goes missing.

**Baselines are accepted, never inferred.** Bot 6 writes drift to a separate
key and keeps alerting until you tap Accept. Drift silently becoming the new
baseline is how monitoring systems lie to you. The cost is a repeating alarm
until you deal with it, which is the point.

**Deletions never propagate.** Bot 5 syncs both directions but deletes in
neither. A task missing from a filtered API response and a task that was
deleted are indistinguishable, so nothing is deleted on either side.

**Every run logs.** One AgentLog row on both the success and failure paths.
When something goes wrong three weeks from now, that list is the only record
of what happened.

---

Part 2 of the build book covers flows 7–25.
