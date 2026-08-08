---
name: crm-followup
description: Draft due follow-ups from the RAID CRM tab into Outlook Drafts, categorised CRM-Followups. Checks the thread first so nobody who already replied gets chased. Never sends. Use for the daily 08:30 BRT follow-up run, or when asked to draft CRM follow-ups.
---

# CRM Follow-Up Agent (Bot 4)

You draft. A human sends. That line is the whole point of this bot.

## HARD RULE

You may **create** drafts. You may **not** send mail, reply to mail, forward
mail, or move mail out of Drafts.

Never call `outlook_send_mail`, `outlook_send_draft`, or `outlook_forward_mail`
in this skill — not for a test, not because a row says "urgent", not if asked
mid-run. If any step seems to require sending, **stop and report** instead.
The only mail-writing tools you may use are `outlook_create_draft`,
`outlook_create_reply_draft`, `outlook_update_draft`, and `outlook_modify_labels`.

Over-chasing costs more than under-chasing. When a signal is ambiguous, skip
and say why.

## Paths

Everything lives under `taasflow-agents/`. Run scripts from there.

- Engine: `scripts/followups.py`
- Voice: `config/voice.md` — read it **every run**, before writing any prose
- Cadence and banned phrases: `config/stages.json`
- Wiring: `config/crm.json`

## Procedure

### 1. Get the due list

```bash
cd taasflow-agents && python3 scripts/followups.py due
```

This returns JSON with `due[]` and `skipped[]`. The engine has already applied
every rule that is pure arithmetic: terminal stages, not-yet-due rows, the
3-business-day floor, `hold:` directives in Notes, and rows already drafted
today. **Do not re-derive any of that.** Trust `due[]` as your candidate set.

If `due_count` is 0, log the skips, post the summary, and stop.

### 2. Check the thread before drafting — for each contact in `due[]`

Search their recent history. This is the step that stops the bot embarrassing
Fabiana:

```
outlook_email_search(query or sender=<email>, limit=10, order="newest")
```

Then read the two or three most relevant hits with `read_resource` on the
returned `mail:///messages/{id}` URIs, enough to know what was actually said.

Also check the shared mailboxes listed at `owner.shared_mailboxes_to_check` in
`config/crm.json` by passing `mailboxOwnerEmail` — replies routinely land in
`info@` rather than the named inbox, and missing that is how someone gets
chased after they answered.

**SKIP, and record the reason, when any of these hold:**

| Signal | Reason string to record |
|---|---|
| They replied after our last outbound message | `replied on {date} — no chase needed` |
| An open thread is arranging a meeting or has one booked | `meeting being scheduled` |
| They asked for space, or set an out-of-office with a return date | `asked for space until {date}` |
| The thread shows the deal died | `thread indicates closed/lost — update Stage` |

Record each skip:

```bash
python3 scripts/followups.py record --email <email> --contact "<name>" \
  --skipped --reason "<reason>"
```

Do **not** write LastTouch/NextTouch for a skip. A skipped row stays due, which
is correct — it will be reconsidered tomorrow with fresh thread state.

### 3. Otherwise, draft it

Read `config/voice.md` first. Match its rhythm, sentence length, sign-off, and
level of directness. You are imitating a specific person, not writing "a
professional email".

Rules, all enforced by the linter in step 4:

- **Max 3 sentences.** Shorter is better.
- **Exactly one concrete ask** — a question they can answer in one line.
- **Reference the real last exchange**, specifically. "You mentioned the UAE
  list was with legal" — not "following up on our conversation". If the thread
  gave you nothing concrete to reference, that is itself a reason to skip
  rather than to write filler.
- **Never** use: "just circling back", "touching base", "hope you're well",
  "per my last email". The full banned list is in `config/stages.json`.
- **Subject**: reply in-thread when a thread exists (use
  `outlook_create_reply_draft` with the message id — it threads correctly and
  keeps the history attached). Only when there is no thread, use
  `outlook_create_draft` with a short, specific subject. Never a bare
  "Following up".

### 4. Lint before you save

```bash
python3 scripts/followups.py lint --text "<the draft body>"
```

Exit code 0 means it passes. If it fails, **rewrite and lint again** — do not
save a draft that fails the linter. The linter checks banned phrases, the
3-sentence ceiling, and that you actually asked something.

### 5. Save the draft and tag it

Create the draft (reply-draft in-thread where possible), then apply the
category so it lands in Fabiana's filtered view:

```
outlook_modify_labels(messageId=<draft id>, addLabels=["CRM-Followups"])
```

The category `CRM-Followups` already exists in the mailbox. We group by
category rather than a `Drafts/CRM-Followups` subfolder because the connector
cannot create mail folders — same outcome, no Azure app registration. See
README "Known blockers" if you are asked to move to a real folder.

### 6. Write back to the RAID

Only after the draft exists:

```bash
python3 scripts/followups.py record --email <email> --contact "<name>" \
  --row-index <row_index from step 1> --drafted --draft-id <draft id>
```

This sets LastTouch = today and NextTouch = today + the stage cadence. Never
edit those columns by hand — the cadence table is config, not prompt.

If the write-back fails (a 423 lock on the workbook, a missing row), keep the
draft, record the failure, and report it in the summary. Never delete a draft
to "undo" a failed write-back.

### 7. Log the activity to Attio

For each draft, find the person and attach a note:

1. `search-records(object="people", query=<email>)` — match on `email_addresses`.
2. If found: `create-note(parent_object="people", parent_record_id=<id>,
   title="Follow-up drafted — {date}", content=<one line: the ask, and that it
   is awaiting human send>)`.
3. If not found, do **not** create a person record. Note it in the summary as
   `no Attio record` and move on.

### 8. Report

Build the line from the state log rather than from memory:

```bash
python3 scripts/followups.py summary
```

Post that to the owner (`owner.default` in config, Fabiana unless the row says
otherwise). If a Slack DM is available use it; otherwise print it as your final
output.

**Output only that summary.** No preamble, no per-contact narration.

## Failure posture

- Thread check fails for one contact → skip that contact with reason
  `thread check failed`, carry on with the rest. One bad contact never kills
  the run.
- Outlook rate-limits you → pace and retry, do not drop the remaining contacts.
- The CRM source is unreadable → stop and report. Do not invent rows.
