# Ownership matrix — who actually does what (Bots 18–25)

The fleet's job is that nothing is ever forgotten. A human's job is that nothing dumb is ever sent.
This table is that split, made explicit, so no one has to guess whether a bot "handled it."

| Bot | Class | PA owns | External key | Human / Claude owns |
|---|---|---|---|---|
| 18 GBP Operator | `HYBRID` | Content factory, archive de-dup, calendar, queue folder, Teams nudge | — | Posting to the profile (Claude via Chrome, or paste); monthly audit |
| 19 Review Sentinel | `PA_PLUS_KEY` | Daily poll, diff vs state, draft generation, routing, rollup | DataForSEO / Outscraper | Sending the response; the decision to file a removal report |
| 20 Rank Tracker | `PA_PLUS_KEY` | Weekly SERP pull, position parse, delta math, drop alerts, monthly summary | DataForSEO | Reading the alert and deciding whether to act |
| 21 Ad Watchdog | `PA_PLUS_KEY` | Webhook receive, 7-day baseline, threshold checks, contextual alert | — (Ads Script, free) | Every actual change to an ad account |
| 22 Site Pre-Launch QA | `HYBRID` | Sitemap/robots/title/canonical/NAP checks on raw HTML | — | The JS-rendered pass: per-route meta, redirects, UTM, schema (Claude browses) |
| 23 Lead Speed | `PURE_PA` | Parse, Attio create, Teams card, 15/45-min escalation, timing metrics | — | Claiming the lead. Sending the holding reply. |
| 24 Apollo Outreach | `PA_PLUS_KEY` | Reply classification, routing, snoozes, unsubscribes, Friday stats | Apollo | **All sequence copy.** The bot never writes or edits a sequence. |
| 25 Knowledge Librarian | `PA_PLUS_KEY` | Search fan-out, cited answer, weekly change digest, sharing sweep | Notion (Graph is included) | Deciding what the answer means; fixing the doc that was wrong |

## Hard guardrails encoded in this kit

1. **No bot sends client-facing content.** Bots 18/19/24 write to `pending/` or Drafts. The only
   outbound messages any flow sends are internal (Teams, and Bot 23's escalation).
2. **Bot 24 has no write path to sequence copy.** Its Apollo calls are read + route + snooze +
   unsubscribe. There is deliberately no `sequences_update` step in the definition.
3. **Bot 19 never argues.** The rubric forbids restating a dispute in public and caps every
   litigation-adjacent reply at two dry sentences.
4. **Bot 25 cannot answer from memory.** The rubric is answer-only-from-provided-results, and an
   un-answerable question must return "not documented — closest matches:" rather than a guess.
5. **Bot 22a never reports a pass it did not test.** A JS-rendered site returns `INCONCLUSIVE`
   on meta checks, not `PASS` — that distinction is exactly how the Highlander sitemap bug hid.

## Escalation ladder (shared by 19, 20, 21, 23)

| Severity | Channel | Timing |
|---|---|---|
| Informational | Digest into the daily brief (Bot 2) | Next morning |
| Notable | Post to the bot's Teams channel | Same run |
| Owner-actionable | Teams **DM** to `Clients.AccountOwner` | Same run |
| Unclaimed / breached | Re-post tagging John + urgency framing | +15 min, then +45 |

Nothing pages anyone at night. Every scheduled flow runs inside the local working window
defined in `foundation/environment-variables.md` (`taasflow_QuietHours`).
