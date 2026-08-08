# TaaSFlow · Power Automate Build Kit — Book 2

Everything Build Book 2 (Bots 7–17, *Daily Ops & Client Delivery*) needs to exist
as files rather than as prose: the rubrics that go in the SharePoint library, the
Parse JSON schemas that get pasted into the flows, the list schemas, a
provisioning script, and a build spec per bot at click-path detail.

Book 2 assumes Book 1's foundation. That foundation is not in this repo, so
`shared/` carries the parts Book 2 actually depends on — the Claude HTTP action,
the Try/Catch pattern, cursors and the shared dedupe list. Where Book 1's bots
are referenced (Bot 1's sweep, Bot 2's daily brief, Bot 4's CRM chaser, Bot 6's
DNS monitor), the specs say what the integration point is and what to do while it
does not exist yet.

## What is here

```
taasflow/
├── rubrics/          12 .txt files → upload to the SharePoint Rubrics library
├── schemas/           8 .json      → paste into Parse JSON actions
├── data/              list + table schemas, seed rows
├── scripts/           idempotent PnP provisioning
├── shared/            the foundation Book 2 assumes
├── flows/             00-build-order.md + one spec per bot
└── index.html         build console — progress tracker, open in a browser
```

## Start here

```powershell
Install-Module PnP.PowerShell -Scope CurrentUser
./taasflow/scripts/Provision-TaaSFlow.ps1 -SiteUrl https://<tenant>.sharepoint.com/sites/TaaSFlow -WhatIf
./taasflow/scripts/Provision-TaaSFlow.ps1 -SiteUrl https://<tenant>.sharepoint.com/sites/TaaSFlow
```

Then read `flows/00-build-order.md`. It is the only file that matters on day one.

**Build Bot 17 first**, not Bot 7. It is weekly, has no cursor, no dedupe, one
model call, and its output lands in Drafts where a mistake is invisible. It
exercises every piece of shared machinery and none of the hard parts. Everything
after it is largely copy-paste.

## The seven things that are not in any file

The provisioning script prints these at the end; they cannot be scripted:

1. Teams `#bot-alerts` channel, and its id in `AgentState/bot-alerts-channel`
2. The three real addresses in `AgentState/our-access-emails`
3. Your existing clients in the `Clients` list (Domains, Owner, TeamsChannelId, Reports)
4. Seven Outlook colour categories: CLIENT_ACTION LEAD APPROVAL WAITING URGENT INTERNAL FYI
5. An Outlook mail folder `Chases` (Bots 10, 14, 17 all write there)
6. The Excel workbook with tblWorkplan / tblWeeklyRAID / tblCRM
7. Key Vault secret `anthropic-api-key`

Plus two **team habits**, which are the real prerequisites for Bots 14 and 17 and
the ones most likely to be skipped:

- Awaiting sign-off = a tblWorkplan row with `Status = awaiting-approval` and
  **Owner = who we're waiting ON**, not the requester.
- Access granted or lost = update the `ClientAccess` row. Ten seconds.

Neither bot has a data source until these happen. Announce them, wait a week, see
whether rows appear, then build.

## Conventions that are load-bearing

- **Rubrics live in SharePoint, never inline in a flow.** Editing behaviour is
  editing a text file — no flow edit, no republish. Versioning on the library is
  the rollback.
- **The cursor advances at the end of TRY, never in FINALLY.** A cursor advanced
  on a failed run turns one failure into permanently skipped data.
- **Concurrency 1 on every loop that writes to Excel.** Parallel row writes lose
  rows and do not error.
- **Everything client-facing lands in Drafts.** Bots 10, 12, 14 and 17 all draft;
  a human sends. That is deliberate and it is what keeps the quality trust.
- **Batch model calls.** One call for a whole batch, not one per item. It is the
  difference between $6/month and $60 on Bot 8.
- **Slim payloads with Select before they reach the model.** Raw HTML email
  bodies are the single most common cost overrun.
- **`E. South America Standard Time`** on every trigger. Set the timezone on the
  trigger; never compensate the hour by hand.

## Cost

≈ **$70/month** at the volumes in `flows/00-build-order.md`, dominated by the two
opus bots (11 Meeting Prep, 13 Account Intel). If it needs to come down, move Bot
11 to sonnet first — tightest rubric, most prescribed structure, least synthesis
to do. Leave Bot 13 on opus.

Every number there is a guess until `AgentLog.TokensIn/TokensOut` has two weeks
of real data. Watch that before tuning anything.

## Definition of done, per bot

1. Catch scope tested by deliberately breaking it (rename the rubric file).
2. AgentLog row written on both a success and a failure.
3. Three consecutive days running quietly — Teams messages to yourself, drafts to
   your own mailbox — before it touches a client-visible surface.
4. Cursor advance at the end of TRY.

## Not in this book

Book 1 (Foundation, Bots 1–6) and Book 3 (Marketing, Growth & Knowledge, Bots
18–25) are separate. Two forward references appear here and both are written to
degrade safely: Bot 9 fires Bot 23's lead intake (falls back to a Teams DM + CRM
row), and Bot 12 reads Bot 20's `tblRanks` (the pull is wrapped in a
continue-on-failure scope and the rubric handles `metrics: null`).
