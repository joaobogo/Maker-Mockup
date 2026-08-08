# Bot 4 — CRM Follow-Up Agent

Daily, it reads the RAID's CRM tab, finds every contact whose next touch is
due, checks Outlook so it never chases someone who already replied, and writes
a ready-to-send follow-up into Drafts.

Fabiana's job changes from "remember, dig, compose ×20" to "read, tweak, send."
The machine kills the blank page and the forgetting. **The human stays the
sender** — the bot cannot send, by design and by structure.

---

## How this was built, and why it is cheaper than the spec

The build instructions assume an Azure app registration, a `Drafts/CRM-Followups`
mail folder, and shell scripts hitting Graph directly. This workspace already
has authenticated Microsoft 365 and Attio connectors, so three things changed:

| Spec | Built | Why |
|---|---|---|
| Graph app registration + `Mail.ReadWrite` token | The **Microsoft 365 connector** already signed in as `john.kasprzak@taasflow.com` | No Azure registration, no secret rotation, no consent flow. `scripts/graph.sh` still ships for headless boxes. |
| Drafts subfolder `CRM-Followups` | Outlook **category** `CRM-Followups` (already created) | The connector cannot create mail folders. A category groups drafts just as well and Fabiana filters on it. Folder path documented below if you ever want it. |
| All logic in the prompt | Logic split: **`followups.py` decides, the model writes** | Date maths, cadence, and skip rules are arithmetic. Running them in code makes them testable offline and stops the model re-deriving them every morning. |

The model is left with exactly the two jobs that need judgement: reading a
thread to decide "have they already replied", and writing prose in Fabiana's
voice.

---

## Layout

```
taasflow-agents/
├── config/
│   ├── crm.json          wiring: source, columns, drafts grouping, owner
│   ├── stages.json       cadence per stage, banned phrases  ← tune HERE
│   └── voice.md          10 real sent follow-ups            ← fill this in
├── data/
│   └── crm.sample.csv    template for the CRM working copy
├── scripts/
│   ├── followups.py      the engine: due / record / summary / lint
│   ├── crm_source.py     RAID access layer (csv | xlsx | graph)
│   ├── graph.sh          raw Graph fallback, headless only
│   ├── attio.sh          raw Attio fallback, headless only
│   └── run.sh            preflight + hand-off to the skill
├── tests/
│   ├── test_followups.py 32 offline tests, stdlib only
│   └── fixtures/
└── state/                run log + logs (gitignored)
```

The skill itself lives at `.claude/skills/crm-followup/SKILL.md` in the repo
root, so `/crm-followup` works from a Claude session.

---

## Setup

**1. Voice file — do this first, it matters most.**

Open `config/voice.md` and paste in 10 follow-ups you or Fabiana actually sent.
Verbatim, imperfections included. `run.sh` refuses to start while the
`PASTE A REAL FOLLOW-UP HERE` placeholders remain — that guard is deliberate,
because an unfilled voice file is exactly how this bot ends up sounding like a
bot.

**2. CRM working copy.**

```bash
cp data/crm.sample.csv data/crm.csv
```

Then replace the sample rows with a CSV export of the RAID's CRM tab. Required
columns: `Contact, Company, Email, Stage, NextTouch, LastTouch, Owner, Notes`.

**3. Check it runs.**

```bash
python3 tests/test_followups.py     # 32 tests, no network
./scripts/run.sh crm-followup --dry-run
```

The dry run stops before any model call or mailbox write and prints the due
list as JSON.

---

## Daily use

```bash
./scripts/run.sh crm-followup
```

Or, inside a Claude session, just `/crm-followup`.

Either way the sequence is: due list → thread check per contact → draft or skip
→ lint → save draft + category → write back LastTouch/NextTouch → Attio note →
one summary line to the owner.

---

## Notes column directives

Two escape hatches from the stage defaults, parsed deterministically:

| Write in Notes | Effect |
|---|---|
| `cadence:7d` | Overrides the stage cadence for that contact |
| `hold:2026-09-01` | Never drafts before that date, regardless of NextTouch |

Everything else in Notes is context the model reads when drafting.

---

## Cadence

Edit `config/stages.json`, never the prompt:

| Stage | Business days to next touch |
|---|---|
| lead | 3 |
| proposal | 2 |
| waiting-on-client | 5 |
| negotiation | 3 |
| discovery | 3 |
| _anything else_ | 3 |

`min_business_days_between_touches: 3` is the floor that stops over-chasing,
applied regardless of stage.

---

## Scheduling

08:30 BRT is 11:30 UTC. Weekdays only.

**Preferred — a Routine**, because the skill needs the Outlook and Attio
connectors, which are authenticated per Claude session:

> Create a Routine on `30 11 * * 1-5` that fires a fresh session with the
> prompt: `Run /crm-followup for today.`

**Cron**, if you have a box with the `claude` CLI logged in:

```cron
# 11:30 UTC = 08:30 BRT
30 11 * * 1-5  cd ~/Maker-Mockup/taasflow-agents && ./scripts/run.sh crm-followup
```

Plain cron on a bare box without a Claude session will not have the connectors;
that is the case where `graph.sh` and `attio.sh` earn their keep, and where you
do need the Azure app registration after all.

---

## Test plan

1. **Skip logic.** Seed three rows at your own alt addresses: one due, one
   already-replied, one touched yesterday. Expect 1 draft, 2 skips with correct
   reasons. `tests/fixtures/crm.test.csv` is exactly this shape and is covered
   by the offline suite; the already-replied case needs a live mailbox because
   only the thread check can catch it.
2. **Voice check.** Fabiana reads 5 drafts blind next to 5 of her own. If she
   can instantly tell which is which, add more examples to `voice.md`.
3. **Write-back.** Confirm LastTouch/NextTouch moved on drafted rows only, and
   that the Attio note landed on the right person.
4. **Sending is impossible.** `./scripts/graph.sh send` exits 64 with a refusal
   before touching the network. Ask the skill to send a draft in a dry run — it
   must refuse and report. If you split app registrations, also confirm the
   token 403s on `sendMail`.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Drafts too generic | Thread pull too shallow — raise `thread_lookback_messages` in `stages.json`; enrich the Notes column. Usually it is really the voice file: add more examples. |
| Chased someone who replied | Reply landed in another mailbox. Add it to `owner.shared_mailboxes_to_check` in `crm.json`. |
| Duplicate drafts across days | LastTouch write-back failed (423 lock on the workbook). The `state/runs.jsonl` guard already blocks a second draft *the same day*; for the cross-day case, check the run log for write-back failures. |
| Wrong cadence per stage | Tune the table in `config/stages.json`, not the prompt. |
| `run.sh` refuses to start | The voice file still has placeholders, or the config JSON does not parse. The log says which. |
| Linter rejects every draft | It requires a question mark — one concrete ask. If a contact genuinely has nothing to ask, that is a skip, not a draft. |

---

## Known blockers

Two things could not be finished from here, both needing a human with the right
access:

**1. The live RAID cannot be read through the API.** `John.xlsx` in OneDrive
carries an encrypting sensitivity (Purview) label; Microsoft Graph returns 406
and refuses conversion for any app that cannot decrypt it. It also does not yet
have the `tblCRM` named table that Bot 1 was to create. Until then the engine
runs off `data/crm.csv`. To move to the live workbook, either:

- remove or downgrade the sensitivity label on the RAID, add the `tblCRM` table,
  then set `source.mode` to `graph` (drive and item IDs are already in
  `crm.json`) and export a `GRAPH_TOKEN`; or
- keep a synced local copy and set `source.mode` to `xlsx` (`pip install openpyxl`).

**2. Bot 1's foundation does not exist in this repo.** The spec lists it as a
prerequisite. Nothing here depends on it — the source layer was written to be
pluggable precisely so this bot did not have to wait — but the retry/park
pattern for 423 locks referenced in the spec has no shared implementation to
reuse yet.

---

## Scope note

This bot deliberately does not pull from Apollo sequences. Apollo already
automates cold outreach; this is for the warm middle — real conversations that
went quiet. Keeping them separate is what stops a lead being double-touched
from both systems on the same morning.
