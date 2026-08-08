# Build order — Bots 7–17

Do not build in numeric order. Build in dependency order, and get one bot fully
working (including its Catch scope) before starting the next. A half-built fleet
is worse than three finished bots, because you stop trusting all of them at once.

## Before any flow

| # | Thing | Where | Why it blocks |
|---|---|---|---|
| 0.1 | Run `scripts/Provision-TaaSFlow.ps1` | SharePoint | Every bot reads AgentState |
| 0.2 | Key Vault secret `anthropic-api-key` | Azure | Every Claude call |
| 0.3 | `#bot-alerts` Teams channel + its id in AgentState | Teams | Every Catch scope |
| 0.4 | Populate `Clients` list | SharePoint | Bots 7, 8, 9, 11, 12, 13 |
| 0.5 | Excel workbook with tblWorkplan / tblWeeklyRAID / tblCRM | SharePoint | Bots 7–10, 12, 14, 15 |
| 0.6 | Solution created, all flows built **inside** it | Power Automate | Export/import, environment variables |

> Build every flow inside a **Solution**. A flow built outside one cannot be
> exported cleanly, cannot use environment variables, and has to be rebuilt by
> hand when you move environments. This is a 30-second decision that costs a week
> to reverse.

## The order

### Wave 1 — prove the pattern (week 1)

| Bot | Why first |
|---|---|
| **17 · Access Auditor** | Weekly, low volume, no cursor, no dedupe, one Claude call, output lands in Drafts where a mistake is invisible. The cheapest possible place to get the Claude HTTP action, the two Parse JSONs, and the Try/Catch scope right. Everything after this is copy-paste. |
| **15 · Workload Radar** | Mostly pure PA. Proves the Excel read path and the deterministic-maths-then-thin-model pattern. |

### Wave 2 — the daily spine (week 2)

| Bot | Depends on |
|---|---|
| **9 · Inbox Triage** | Outlook categories created first. Highest volume — build the cheap gate BEFORE the model call and watch the run history for a day before letting it draft. |
| **10 · Follow-Up Chaser** | tblCRM populated (it filters against it) |
| **14 · Approval Manager** | The team habit announced in Teams first. No habit, no data, no bot. |

### Wave 3 — the meeting loop (week 3)

| Bot | Depends on |
|---|---|
| **7 · Meeting → Tasks** | Attio API access; `Clients.TeamsChannelId` populated |
| **11 · Meeting Prep** | Bot 7 (it reads Bot 7's recaps and RAID rows) |
| **8 · Client Request Detector** | Shared `seen-hashes` — and the one-sentence edit to Bot 1's rubric |

### Wave 4 — the deliverables (week 4)

| Bot | Depends on |
|---|---|
| **12 · Weekly Client Report** | Bots 7 + 14 producing data for a full week first. Run it once against a week of real data and read the output before you let it draft an email. |
| **13 · Account Intelligence** | Everything above. It is a reader, not a writer — build it last, it will be the best-fed. |
| **16 · New Client Setup** | Independent of all of them, but only pays off when the fleet exists. Build when the next client signs, not before. |

## The rule for every bot

A bot is **not done** until:

1. The Catch scope has been tested by deliberately breaking it (wrong rubric
   path is the fastest way).
2. It has written an AgentLog row on both a success and a failure.
3. It has run for **three consecutive days in a quiet mode** — Teams messages to
   yourself, drafts to your own mailbox — before it touches a client-visible
   surface.
4. Its cursor advance sits at the end of TRY, not in FINALLY.

## Cost expectation

| Bot | Model | Runs | Est. tokens/run | Est. $/month |
|---|---|---|---|---|
| 7 · Meeting Tasks | sonnet | ~5/day (only on new transcripts) | 12k in / 1k out | ~$8 |
| 8 · Request Detector | sonnet | 24/day, most exit before the call | 4k in / 0.3k out | ~$6 |
| 9 · Inbox Triage | haiku | ~60/day after the gate | 1.5k in / 0.4k out | ~$4 |
| 10 · Chaser | sonnet | 1/weekday | 8k in / 1.5k out | ~$2 |
| 11 · Meeting Prep | opus | ~4/weekday | 15k in / 0.8k out | ~$25 |
| 12 · Client Report | sonnet | ~8/week | 10k in / 1k out | ~$3 |
| 13 · Account Intel | opus | on demand, ~10/week | 25k in / 1k out | ~$18 |
| 14 · Approval Nudge | sonnet | 1/weekday, often empty | 2k in / 0.5k out | ~$1 |
| 15 · Workload | sonnet | 1/week | 3k in / 0.3k out | <$1 |
| 16 · New Client Setup | none | per signing | — | $0 |
| 17 · Access Auditor | sonnet | 1/week | 5k in / 2k out | ~$1 |

**Book 2 total ≈ $70/month** at the volumes above, dominated by the two opus
bots. If that number needs to come down, move Bot 11 to sonnet first — it has
the tightest rubric and the least synthesis to do. Do not move Bot 13; wide
synthesis over messy multi-source input is exactly what the expensive model is
for, and it runs on demand rather than on a timer.

Watch the real numbers in `AgentLog.TokensIn/TokensOut` for two weeks before
tuning anything. Every estimate above is a guess until it isn't.
