# Bot 24 — Apollo Outreach Manager · BUILD

**Class:** `PA_PLUS_KEY` (Apollo + Attio) · **Requires Bot 23 to be live first.**

## The guardrail, stated first

This bot **reads, classifies and routes. It never writes or edits sequence copy.** There is
deliberately no `sequences_update` action anywhere in `definition.json`, and adding one is a
change to the fleet's contract with its humans, not a feature. Copy changes stay human — or a
Dispatch session when you want rewrites.

The one write it performs is *removing* people from sequences on unsubscribe. Erring toward
over-removal is the cheap direction: the cost of over-removing is one lost prospect, the cost of
under-removing is a complaint.

## Before you start

- Bot 23 live, and its webhook URL in `taasflow_Bot23WebhookUrl`.
- `taasflow_ApolloApiKey`, `taasflow_AttioApiKey`, `taasflow_Channel_Growth`.
- Rubrics: `apollo-reply-classifier.txt` → `rubric_apollo_reply_classifier`,
  `apollo-weekly.txt` → `rubric_apollo_weekly` (24b).

## Build 24a — hourly reply triage

1. Recurrence, hourly, 08:00–18:00, weekdays only.
2. Read the `apollo-cursor` state row. Cold start looks back **2 hours**, not "everything"
   (see Gotchas).
3. HTTP → Apollo `emailer_messages/search`, `email_direction: ["received"]`, since the cursor.
4. Condition on there being any replies. One Haiku call classifies the **whole batch**.
5. Apply to each classification → **Switch** on the label:

| Label | Action |
|---|---|
| `positive` | POST to Bot 23's webhook — a warm reply *is* a lead, same 15-minute clock |
| `question` | Same as positive. A question is a bought minute of attention. |
| `not-now` | Attio task at `snooze_until`, else +45 days |
| `unsubscribe` | Apollo remove-from-sequence + an `AgentLog` row |
| `OOO` | Note the return date; 24b reconciles next-touch |
| *default* | Post to `#growth` — objections, bounces, and every low-confidence call land in front of a human |

6. Advance the cursor **after** the whole batch is routed.

## Build 24b — Friday 16:00

Separate flow. Apollo sequence stats → build the deterministic table → one Sonnet call with
`rubric_apollo_weekly` → post to `#growth`.

The rubric's volume gate is the point of that flow: **<50 sends per sequence, or <30 per step,
is not judgeable.** Inventing a pattern from twelve sends is the expensive failure here, because
someone will rewrite working copy on the strength of it.

## Test it

1. Reply to one of your own sequences from a test inbox with "sure, what times work?" — expect
   `positive`, a lead card in `#leads` within a minute, and the 15-minute clock running.
2. Reply "please remove me" from another — expect the Apollo removal plus an `AgentLog` row.
3. Reply "not interested" — expect `objection` in `#growth`, **not** an unsubscribe.
4. Check that a "not interested, take me off your list" is classified `unsubscribe`.

Test 3 vs 4 is the classifier's whole job. If it collapses them together, the rubric did not load.

## Gotchas

- **The cold-start window is two hours, not unbounded.** A first run against "all replies ever"
  would classify thousands of dead threads, DM someone about all of them, and cost real money.
- **The cursor advances last.** A failure mid-batch means the next run re-reads the hour.
  Duplicate Teams cards are recoverable; a silently skipped positive reply is not.
- The Switch's **default branch is the safe branch** — anything unrecognised goes to a human
  rather than being dropped.
- `positive` and `question` route through Bot 23 rather than reimplementing lead handling. If you
  find yourself adding Attio calls here, stop: that logic already exists, once, in Bot 23.
- A forward to a colleague is `positive` with a `referral` — the new contact matters more than
  the reply did.
