# Bot 5 — RAID ⇄ Attio Sync

Nightly reconcile of the two places truth lives: the RAID workbook (the plan of
record) and Attio (where the team works). New RAID rows become Attio tasks on
the right client record; Attio tasks that never made the RAID get imported;
status changes flow by fixed rules; every change lands in `tblSyncLog` so
Thursday-you can see exactly what Tuesday night did.

Deterministic where it can be, and explicitly undecided where it cannot — the
run never guesses a pairing it is not sure of.

## Quick start

```bash
cd taasflow-agents
python3 -m pip install -r requirements.txt

# 1. build the test fixtures (a workbook + a set of Attio tasks)
python3 tools/seed_fixture.py fixtures

# 2. run the whole pipeline offline, no API key, no live workspace
./scripts/run.sh raid-attio-sync --mock \
  --mock-tasks fixtures/mock-tasks.json \
  --workbook fixtures/FGV_Command_Center_CRM_RAID.test.xlsx --live

# 3. see what it could not decide
./scripts/run.sh digest
```

## Going live

`dry_run` is `true` in `config/config.json`. Leave it that way until the first
three nights have run against a **copy** of the workbook, exactly as the build
plan calls for.

1. **Point at a copy.** Set `workbook_path` to a duplicate of
   `FGV_Command_Center_CRM_RAID.xlsx`, or pass `--workbook`.
2. **Preflight.** `./scripts/run.sh verify` — checks the workbook exists, opens,
   is writable, has the tabs and columns, how many rows are already linked,
   which clients are unmapped, and whether the API key is present.
3. **Set the key.** `export ATTIO_API_KEY=...` (task + record write scope).
4. **Finish `config/clients.json`.** Four clients are mapped from live data —
   three verified, plus `FLOW COMPANIES` flagged (see below) — and the rest are
   stubs. An unmapped client does not block anything: the task is created
   unlinked and flagged. A bare agency name (`MARKET MOVERS`) deliberately does
   **not** inherit a sub-account's record; unlinked-and-flagged beats linked to
   the wrong client.
5. **Three nights dry.** `./scripts/run.sh raid-attio-sync` and read
   `state/summary-latest.txt` each morning. A dry run reports every write it
   *would* make and touches nothing.
6. **Go live.** Set `dry_run: false` (or pass `--live`), then
   `./scripts/install-cron.sh` → `0 2 * * *` (02:00 UTC = 23:00 BRT).

## Commands

| Command | What it does |
|---|---|
| `./scripts/run.sh raid-attio-sync` | the nightly reconcile |
| `./scripts/run.sh verify` | preflight checks, writes nothing |
| `./scripts/run.sh digest` | what needs your eyes |
| `./scripts/run.sh decide <pair-id> yes\|no` | answer a digest pair; commits next run |
| `./scripts/run.sh status` | the last run as JSON |
| `./scripts/run.sh export` | write `/tmp/sync-input.json` and stop |

Useful flags: `--live`, `--dry-run`, `--workbook PATH`, `--mock`, `--full`.

## How matching works

Three tiers, cheapest and most certain first:

1. **`AttioID`** on the RAID row. Exact. Where a steady-state night resolves.
2. **RAID ref inside task content.** The team already writes tasks as
   `[A-152 · FLOW COMPANIES] … | Owner: … | RAID: RSK-020`, so most pairs join
   on an exact key without any fuzzy matching at all. Only trusted when the ref
   identifies exactly one row *and* one task — several live tasks quote the same
   ref (RSK-019 appears on two), and a shared ref is an ambiguity, not a pair.
3. **Fuzzy.** Client + title similarity + due proximity. All three → link and
   write `AttioID` back. Two of three → digest. Fewer → not a pair.

Title similarity is **order-sensitive** on purpose. `UAE campaign list` vs
`UAE list — campaigns` share every word; a token-set score calls them identical
and would auto-link them. Ordered, they score 0.74 against a 0.82 threshold, so
they reach a human instead.

A second, order-*insensitive* measure decides only whether a pair is worth
*asking* about. `UAE list prep` vs `Prepare Flow UAE targeting list` scores 0.36
ordered but 0.67 on shared content words. Without it that pair never reaches the
digest; with it, unrelated same-client work still stays out (`digest_floor`).
This measure can only ever promote a pair into the digest — never into a link.

## Conflict rules

Fixed in `config/config.json`, never improvised.

| Field | Winner | Why |
|---|---|---|
| Status / done-ness | Attio | The team lives there; the workbook lags. |
| Scope, description, due date | RAID | It is the plan of record. |
| Owner | RAID, unless blank | Assignment is a planning act. |
| Deletes | Nobody | Flag instead, either direction. |

## Two constraints worth knowing

**Attio task content cannot be updated via the API.** `PATCH /v2/tasks` accepts
`deadline_at`, `is_completed`, `linked_records` and `assignees` — not `content`.
Title, owner and description all live in content, so a RAID-wins change to any
of them cannot be pushed. Rather than dropping those silently or deleting and
recreating the task (which would destroy comments and history), they are
reported under *"Changes the API would not take"* in the digest for manual
application. Due dates and status flow normally. If Attio ever makes content
updatable, add `"content"` to `attio.updatable_fields` and nothing else changes.

**`FLOW COMPANIES` maps to a suspicious record.** Eight live tasks link to a
record named *"Bobs Masters"*, auto-created from a `taasflow.com` "Book a call"
form submission — not a curated company record. It is mapped so existing
behaviour is preserved, but marked `verified: false` with a warning. Worth
confirming before it becomes load-bearing. The three other mapped clients
(Highlander Building Services, Cogent Law Group, Equipping ELLs) were verified
against the live workspace.

## Safety

- **Nothing is created in Attio until the workbook has proven it can hold the
  link back.** The schema save happens first; if it fails, no writes occur in
  either direction.
- **Parked writes.** The intent to create is written to
  `state/parked-writes.json` and fsynced *before* the Attio call, and cleared
  only after the `AttioID` has been read back off the saved file. A crash
  between the two is recovered on the next run instead of creating a duplicate.
- **A locked workbook stops everything.** Writing to Attio while unable to
  record it in `tblSyncLog` would be a silent change, so the run does neither.
- **Dry run is bit-for-bit inert** — asserted by a test that compares the
  workbook bytes before and after.
- **`sync-pull.sh` backs the workbook up** before each scheduled run and keeps
  the last 14.

## Tests

```bash
python3 -m unittest discover -s tests -t . -v
```

34 tests, covering the build plan's test plan and the invariants around it:

- the four seeded cases (create, import, status-from-Attio, due-from-RAID), each
  landing per the conflict table and each logged;
- the near-match trap digests instead of auto-linking;
- **idempotence** — a second and third run in a row write nothing, in either
  system;
- deletes never propagate; a vanished task is flagged, the link is kept;
- an ambiguous RAID ref is not auto-linked;
- a locked workbook blocks writes in both directions;
- a crash between create and save does not duplicate the task;
- `yes`/`no` decisions commit on the next run, and `no` settles to a no-op;
- an agency name does not inherit a sub-account's Attio record;
- missing `AttioID` column and missing sync tab are rebuilt.

## Layout

```
config/config.json     conflict table, thresholds, paths — the only place rules live
config/clients.json    client header -> Attio record id
raid_attio_sync/       matching, diff, workbook, attio, digest, engine
skills/raid-attio-sync/SKILL.md
scripts/               run.sh, sync-pull.sh, install-cron.sh
tools/seed_fixture.py  builds the test-plan fixtures
tests/                 the suite above
state/                 run output: digests, summaries, parked writes, decisions
```

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Duplicate Attio tasks | Shouldn't happen: creates are parked before the API call and only released once `AttioID` reads back off disk. If it does, check `state/parked-writes.json` for entries that never cleared — that is the crash record. |
| Status ping-pong | Both sides changed within 24h; the table says Attio wins. If that is wrong in practice, change the config, not the run. |
| Runaway digest | First run on a messy backlog. Do one manual pairing session for history, then nightly stays small. Do not raise the threshold — that trades a visible question for a silent wrong link. |
| "workbook locked" | Someone has it open in Excel, or a `~$` lock file was left behind. Nothing was written. |
| Everything lands in the digest | Titles differ too much for tier 3 and the tasks carry no `RAID:` ref. Add refs to task content and the next run joins on an exact key. |
