---
name: raid-attio-sync
description: Nightly reconcile of RAID workbook and Attio. Deterministic diff
  first; you only judge fuzzy matches and compose the digest.
---

# raid-attio-sync

The script does the reconcile. You do the judgement it deliberately refuses to
make. Run it, read what it could not decide, and write the digest.

## Run it

```bash
cd ~/taasflow-agents
./scripts/run.sh raid-attio-sync          # honours dry_run in config/config.json
./scripts/run.sh raid-attio-sync --live   # actually writes
```

Everything it did lands in `state/last-run.json`, `state/digest-latest.md` and
`tblSyncLog`. Read those rather than re-deriving the run.

## Core rules

- **Never delete anything anywhere.** Not a RAID row, not an Attio task, not a
  cell. A RAID row whose `AttioID` no longer resolves is a flag, never a
  cleared link and never a recreated task.
- **Never override the conflict table.** It lives in `config/config.json`:

  | Field | Winner | Why |
  |---|---|---|
  | Status / done-ness | Attio | The team lives there; the workbook lags. |
  | Scope, description, due date | RAID | It is the plan of record; plan changes should be deliberate. |
  | Owner | RAID, unless blank | Assignment is a planning act. |
  | Deletes | Nobody | Flag instead, both directions. |

  If a case does not fit the table, it goes in the digest. If the table is
  wrong in practice, change the config — not the run.
- **A fuzzy pair is confident only if** the client matches **and** title
  similarity is high **and** due dates are within 7 days. Two of three is a
  digest entry, never a link.
- **Write `AttioID` back on every new link.** That is what makes the next run
  cheap: tomorrow the pair is an exact join instead of a fuzzy one.
- **Every write must appear in `tblSyncLog`.** No silent changes. If the log
  cannot be written, nothing else may be written either — the run refuses both
  directions rather than making a change it cannot record.

## What the script settles before you see anything

Matching runs in three tiers, and only the last one is a judgement call:

1. `AttioID` on the RAID row — exact, and where a steady-state night resolves.
2. The RAID ref inside task content (`... | RAID: DEP-027`) — exact, but only
   trusted when that ref identifies exactly one row and one task. Several live
   tasks quote the same ref (RSK-019 appears on two); a shared ref is an
   ambiguity, and ambiguities are flagged, not paired.
3. Fuzzy — client + title similarity + due proximity.

## Your part

**Judge the maybes.** `state/pending-pairs.json` holds each unresolved pair with
its three criteria and both titles. For each one, decide whether they are the
same piece of work. Two titles that share every word in a different order are
exactly the case the script will not call — look at the client, the owner and
what the task actually asks for, not the string.

Record answers; they commit on the next run:

```bash
./scripts/run.sh decide 'ASM-104~tsk-00000001' yes   # link them
./scripts/run.sh decide 'ASM-104~tsk-00000001' no    # not the same task
```

`no` is a real answer, not a deferral: each side then gets its own counterpart
created, and the pair stops being asked about.

**Compose the digest** in the shape the run already writes — the pair, both
sides in full, the criteria that did and did not hold, and the exact command to
confirm. Keep it short enough to answer on a phone.

**DM John the summary**: created X, updated Y, imported Z, N pairs need your
eyes. `state/summary-latest.txt` is already written in that shape.

## Things that are not your call

- Anything the API refused (Attio task **content** is not updatable via
  `PATCH /v2/tasks`, so a RAID-wins change to title, owner or description
  cannot be pushed). Those are listed under "Changes the API would not take".
  Report them for manual application; do not work around them by deleting and
  recreating the task.
- A client missing from `config/clients.json`. The task is created unlinked and
  flagged. Adding the mapping is a one-time config edit, not a run-time guess.
- A locked workbook. The run stops. Do not retry against a copy and merge later.

## First run on a messy backlog

Expect a large digest once. Do one manual pairing session for the history, then
nightly runs stay small. Do not raise the similarity threshold to shrink the
digest — that trades a visible question for a silent wrong link.
