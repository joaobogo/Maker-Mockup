# Bot 2 — Command Center Brief

07:30 BRT, weekdays: read the RAID workbook (the plan), read the last ~16 hours of
reality (email, Teams, Slack, Attio, today's calendar), send John **one** Teams DM
about the difference. It writes nothing else, anywhere.

The value is the diff. A generic inbox summarizer can tell you an email arrived; it
cannot tell you the approval that email was supposed to contain is still missing and
the flight starts Monday. That requires the plan, which is why a silent RAID read
failure is treated as a loud, top-of-brief error rather than a quiet good day.

```
brief-pull.sh          6 read-only pulls  ─→  /tmp/brief-input.json
build_prompt.py        trim + pre-compute ─→  one prompt
run.sh                 one model call     ─→  brief text
validate_brief.py      caps enforced      ─→  conformant brief
graph.sh dm            the only write     ─→  Teams DM to John
```

## Status

Everything in this directory is built and tested offline (`make test` — 51 checks,
including a mock-model end-to-end run of the whole pipeline). It has **not** been run
against live tenants, because that needs credentials only John can issue. The
remaining work is filling in `.env` and `config/people.json`, then `make doctor`.

## Setup

### 1. Azure app registration (Microsoft Graph)

Entra admin centre → App registrations → New registration. Single tenant is fine.

- **Authentication** → Advanced settings → *Allow public client flows* = **Yes**.
  (Device-code sign-in needs this. It is also why no client secret is required.)
- **API permissions** → Microsoft Graph → **Delegated**:
  `User.Read`, `Mail.Read`, `Mail.Send`, `Calendars.Read`, `Chat.Read`,
  `Chat.ReadWrite`, `ChatMessage.Send`, `Files.Read.All`, `Sites.Read.All`
  → Grant admin consent.

Delegated is deliberate. Application permissions would need Microsoft's Protected
API approval for Teams reads and writes — a multi-week request with a justification
form. Delegated mode acts as John and needs none of it. Sign in once:

```bash
cp .env.example .env && chmod 600 .env     # fill AZURE_TENANT_ID / AZURE_CLIENT_ID
make login                                 # prints a code, you enter it in a browser
```

The refresh token lands in `~/.taasflow/graph-token.json` (chmod 600) and renews
itself. It survives reboots; it does not survive a password change or a revoked
session — if the 07:30 run ever mails you an auth error, `make login` again.

`make login` prints John's object id at the end. Put it in `config/people.json`
under `JOHN.aad_id`.

> If you would rather the bot be its own identity than John's, sign in as a service
> account, give it Teams access to John, and set `GRAPH_AUTH_MODE=app` with
> `GRAPH_USER_ID` — but that is the Protected-API path. Don't unless you must.

### 2. The RAID workbook

`RAID_WORKBOOK_PATH` is a path in the signed-in user's OneDrive, e.g.
`/TaaSFlow/RAID.xlsx`. For a file in a Teams/SharePoint library, set `RAID_DRIVE_ID`
and `RAID_WORKBOOK_ITEM_ID` instead.

The workbook must expose **named Excel tables** (Insert → Table → name it in the
Table Design tab), not just ranges — `tblWorkplan`, `tblWeeklyRAID`, `tblCRM` by
default. `graph.sh workbook_read` reads headers and rows and hands the model real
`{"Client": …, "Owner": …, "Due": …}` records, so column order can change without
breaking anything. Change the set with `RAID_TABLES` in `.env`.

### 3. Slack

`search.messages` is a **user**-token API. A bot token cannot call it, whatever the
scope list says.

- Best: a user token (`xoxp-…`) with `search:read` → sees every channel and DM John
  is in.
- Fallback: a bot token (`xoxb-…`) with `channels:history`, `groups:history`,
  `channels:read`, `groups:read` → sees only channels the bot was **invited to**.
  This is the entire explanation for "the brief misses Slack items".

Set `SLACK_SELF_ID` (John's `U…` id) so `@john` mentions get flagged.
`./scripts/slack.sh channels` prints what the bot can actually see.

### 4. Attio and the model

`ATTIO_API_KEY` — an API key with read access to tasks and records.
`ANTHROPIC_API_KEY` — the brief runs on `claude-opus-5`. One call a day on the
strongest model, per the brief: this is the highest-judgment task in the fleet and
it is the message read with coffee. Roughly a few cents a day.

### 5. Verify, then schedule

```bash
make doctor      # every credential, every source, row counts, the model — no writes
make dry         # full pipeline, prints the brief instead of sending it
make brief       # sends the DM
make install-cron
```

`make doctor` is the thing to run when something feels off. It fails loudly on a
zero-row RAID read, because that is the failure that makes the brief look fine and
be worthless.

## Schedule

`30 10 * * 1-5` UTC = 07:30 BRT, weekdays (Brazil has had no DST since 2019).
`install-cron.sh` installs that; on a systemd host with no cron it prints the timer
units in `deploy/` instead, which are timezone-aware and don't need the UTC maths.

On demand from your phone: `./scripts/brief-now.sh` — same skill, same rubric, live
window.

## Tuning it

The rubric is text, in `skills/command-center/SKILL.md`. That is the whole point:
when a call is wrong, you edit one line, not a model.

- Wrong urgency → add a rubric line. One line per correction.
- Too long → the cap is reasserted at the *end* of the skill, where recency makes it
  stick. Keep it last.
- Missed something you'd have acted on → add it as a rubric line, not a special case.

The runner enforces the caps mechanically too: `validate_brief.py` checks the
skeleton, the 5/3/3 line caps and the 250-word ceiling; a violation buys the model
exactly one corrective retry, and if that fails the brief is deterministically
truncated (lowest-priority lines dropped first) and sent anyway. A late brief is
worse than a slightly clipped one.

Every run archives the brief and its input to `logs/brief-YYYY-MM-DD.txt` and
`logs/input-YYYY-MM-DD.json`, so "why did it say that?" is always answerable.

## Test plan

From the build brief, plus what's automated:

1. **`make test`** — 51 offline checks: time-window maths, prompt assembly, cap
   enforcement, the corrective retry, the truncation backstop, and a busy day
   flooded past every cap. No credentials or network needed.
2. **Lunch run** — `make dry` with a live window; read it next to the real inbox.
   Anything it missed that you'd have acted on becomes a rubric line.
3. **The trap** — have Fabiana send a fake client "we need this by tomorrow" at
   22:00. It should top HIGH PRIORITY the next morning.
4. **Caps under load** — `python3 tests/make_fixture.py /tmp/busy.json --busy` then
   `./scripts/run.sh command-center --stdout --input /tmp/busy.json`. It must
   truncate to 5/3/3, not scroll. (Covered in `make test`, worth seeing once.)
5. **A week of tuning** — reply to each morning's DM with what was wrong. Fold it
   into the rubric. It converges fast.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Brief feels generic | The RAID read is failing silently. `make doctor` — it fails on a zero-row read. The diff is the value. |
| Misses Slack items | Bot isn't in the channel. `./scripts/slack.sh channels` lists what it sees; invite it, or use a user token. |
| Wrong urgency calls | Edit the rubric in `SKILL.md`, not the model. One line per correction. |
| Too long | The 250-word cap is the last instruction in the skill — keep it last. The runner truncates as a backstop. |
| Auth errors at 07:30 | Refresh token revoked (password change, admin session reset). `make login`. |
| Teams DM didn't arrive | If the recipient is the signed-in user, Teams has no API-addressable self-chat — it falls back to email automatically and logs that it did. Set a real `aad_id` for a true DM. |
| Cron runs but nothing happens | Cron's `PATH` is minimal. Check `logs/cron.log`; add `PATH=/usr/local/bin:/usr/bin:/bin` at the top of the crontab. |
| Teams read returns 0 | `chats/getAllMessages` needs the delegated `Chat.Read` consent; without it the script falls back to walking recent chats, which is slower but works. |

## Layout

```
scripts/graph.sh        Microsoft Graph: auth, mail, calendar, chats, workbook, the DM
scripts/slack.sh        Slack: search or channel-walk
scripts/attio.sh        Attio: tasks due/overdue, owner and client names resolved
scripts/brief-pull.sh   all six pulls → one JSON; failures become warnings, not crashes
scripts/run.sh          prompt → model → validate → deliver
scripts/brief-now.sh    pull + run (cron and on-demand entry point)
scripts/doctor.sh       preflight for every credential and source
lib/build_prompt.py     trimming + age/overdue arithmetic the model shouldn't do
lib/validate_brief.py   the format contract, and its deterministic --fix
skills/command-center/  the rubric — the file you actually tune
config/clients.json     clients and their aliases
config/people.json      recipients, team roster, our own domains
tests/                  fixtures, a mock Messages API, the offline suite
```

## Security notes

`.env`, `logs/` and the token cache are gitignored and written `chmod 600`.
`/tmp/brief-input.json` contains real client mail and is written `chmod 600` — on a
shared VPS, point `BRIEF_INPUT` somewhere private. The bot has exactly one write
path (`graph.sh dm`); every other Graph, Slack and Attio call it makes is a read.
