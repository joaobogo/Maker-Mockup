# Bot 3 — Weekly RAID Review

Once a week it audits the whole RAID workbook for hygiene — no owner, no date,
stale, contradictory — ranks the findings by consequence, posts a health report
to the team channel, and sends each owner their own short list.

The RAID only works as the company's plan of record if it stays clean. This is
the cleaner.

Runs Mondays at 08:00 BRT (11:00 UTC).

## Two stages, on purpose

**Stage 1 (`scripts/raid-audit.sh`) is a script, not the model.** Deterministic
checks over the workbook export. Whether a date is in the past is not a
judgement call, and the health score is compared week over week — so it has to
come out identical from identical input. Same workbook, same `RAID_NOW`, same
bytes out.

Seven checks:

| Check | Code |
|---|---|
| Owner blank on an open item | `UNOWNED` |
| Due date blank on an open item | `UNDATED` |
| Due date past and status still open | `OVERDUE` |
| Status unchanged ≥ 7 days | `STALE` |
| Closed here, referenced as open in another tab | `CONTRADICTION` |
| CRM row with `NextTouch` in the past | `CRM_OVERDUE` |
| Duplicate-looking rows (same client, similar item) | `DUPLICATE` |

**Stage 2 (`skills/raid-review/SKILL.md`) is Claude.** Rank by consequence,
group by owner, write the messages humans will actually read. It copies the
counts rather than recomputing them — the arithmetic is already settled.

## Layout

```
config/raid.config.json        owners, thresholds, channel ids, not-duplicate pairs
scripts/raid-audit.sh          Stage 1 driver → /tmp/audit.json
scripts/lib/audit.jq           the seven checks
scripts/workbook-export.sh     workbook → normalised JSON (absorbs header drift)
scripts/graph.sh               the only thing that talks to Microsoft Graph
scripts/run.sh                 Stage 2 driver: model → dispatch
scripts/install-cron.sh        the Monday schedule
skills/raid-review/SKILL.md    Stage 2 instructions
fixtures/workbook.seeded.json  deliberately dirty workbook, pinned to 2026-08-10
tests/run-tests.sh             the test plan, executable
state/                         status snapshots between runs (staleness memory)
out/                           dated audits + model responses, for looking back
outbox/                        what DRY_RUN writes instead of sending
```

## Running it

```sh
./tests/run-tests.sh                 # 24 assertions, no credentials needed

RAID_NOW=2026-08-10 ./scripts/raid-audit.sh --fixture   # Stage 1 on the fixture
./scripts/run.sh raid-review                            # Stage 2 + dispatch

./scripts/install-cron.sh            # schedule it
```

### DRY_RUN is the default

With no Graph credentials in the environment, `graph.sh` writes every outbound
message to `outbox/` instead of sending it. That is deliberate: a bot that
messages the whole team and DMs three people should never send by accident, and
it makes the DM-split test runnable without a tenant.

To go live, export `GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID`, `GRAPH_CLIENT_SECRET`
and fill the `${...}` placeholders in `config/raid.config.json` from the
environment. Cron does not read your shell profile — see `install-cron.sh`.

## Scoring

```
score = 100 - 2*unowned - 1*undated - 3*stale_risks     (clamped to 0–100)
```

Stale *risks* are weighted heaviest because a risk nobody has touched in three
weeks is the failure mode this bot exists to catch. Missing dates are cheap to
fix and weighted accordingly.

`severity_hint` on each finding is the cheap half of "rank by consequence, not
count": client-facing rows and risk-tab rows score a point higher than the same
defect on an internal chore. Stage 2 is told to treat it as a starting order and
override it when it can see the real stakes.

## Staleness without a LastModified column

Spreadsheets rarely have one. The resolution order is:

1. `LastModified`, if the sheet has it.
2. Our own snapshot in `state/status-snapshots.json` — what each row's
   status/owner/due-date looked like last run, and when it last moved.
3. `AddedAt`, as the floor.

"Moved" means status, owner or due date changed. Editing the item's wording is
not movement — otherwise a typo fix would reset the clock on a risk nobody is
actually working.

Losing `state/` degrades but does not break: checks 1 and 3 still carry the
signal. It costs precision, not the run.

## What it will not do

- Delete or rewrite item text.
- Reassign owners. It suggests; a human assigns.
- DM anyone who is not a configured owner — `run.sh` resolves every recipient
  from config and skips unknown names loudly.
- Send an "unassigned" DM. That pile rides along in the lead's message.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Staleness always zero | No `LastModified` signal and `state/` is being wiped between runs. Check the state file survives; it is the memory. |
| False duplicates | Raise `duplicate_threshold`, or add the pair to `not_duplicates` in config. Prefer the pair list — loosening the threshold weakens it for everyone. |
| Nudges ignored | Keep the send at 08:00 sharp, and let Bot 2's Friday brief read the `Health` flags so the same items surface twice. |
| `run: model did not return the contracted JSON` | Raw output is kept at `out/raid-review-<week>.raw.txt`. Usually a fence or a preamble; the parser strips fences already. |
| Score jumped with no real change | Compare `out/audit-<date>.json` week to week. `score_inputs` shows exactly which of the three terms moved. |

## Tests

`tests/run-tests.sh` is the build instructions' test plan made executable —
seeded defects surface and rank sensibly, the DM split holds, and the score is
stable across repeated runs. Test 3 (tone check with the team) is a human step;
the suite only verifies the no-scolding instruction is still in the skill.
