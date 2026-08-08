# Bot 23 — Lead Speed-to-Response · BUILD

**Class:** `PURE_PA` · **Build first.** Every other lead-shaped thing in the fleet POSTs here.

## Before you start

- `Clients` list exists with `AttioCompanyID` filled for the clients you care about.
- Environment variables: `taasflow_ClaudeApiKey`, `taasflow_ClaudeModel_Fast`,
  `taasflow_AttioApiKey`, `taasflow_TeamId`, `taasflow_Channel_Leads`, `taasflow_EscalationUser`.
- The `#leads` Teams channel exists and **everyone who might claim a lead is a member with
  mobile notifications on.** This flow's entire value rests on that push actually arriving.
- `rubric_lead_parser` — paste `rubrics/lead-parser.txt` into the environment variable, or into
  a Compose action at the top of the flow if you are not using a solution.

## Build

1. New instant cloud flow → trigger **When an HTTP request is received**. Paste the trigger
   schema from `definition.json`. Save once to generate the URL, then put that URL in
   `taasflow_Bot23WebhookUrl` — Bot 24 and Bot 9 both need it.
2. Add the three `InitializeVariable` actions, then **Response 202 immediately**.
   Do not skip this ordering, and do not move the Response to the end (see Gotchas).
3. HTTP → Anthropic messages, per the definition. Turn on **Secure Inputs** on this action.
4. Parse JSON with the schema given.
5. Condition on `is_actionable_lead`.
6. Attio person (PUT, `matching_attribute=email_addresses` — an upsert) then deal.
7. Teams **Post message in a chat or channel** → `#leads`. Capture the message id.
8. Delay 15 min → **HTTP with Microsoft Entra ID**, GET the message, check `reactions`.
9. Escalate → delay 30 → re-check → Outlook **Create draft** (never Send).
10. Log to `AgentLog`.

## Wire the sources into it

| Source | How |
|---|---|
| Website form notification email | Separate flow: Outlook trigger with a subject filter → POST here with `source_hint: "outlook"` |
| Google LSA lead email | Same, matching the LSA sender |
| Microsoft Forms | Forms trigger → POST here with `source_hint: "forms"` |
| Bot 9 triage, category=LEAD | Bot 9 already POSTs; just give it the URL |
| Bot 24 Apollo positive reply | Already wired in `bot24`'s definition |

Keep the sources as thin separate flows. One trigger per flow, all funnelling into this child —
that way adding a lead source never risks breaking the escalation logic.

## Test it

1. POST a fake lead with `curl` (a paste-in body is in `TEST.http` shape below).
2. Confirm within one minute: card in `#leads`, person + deal in Attio, `AgentState` row.
3. **Do not react.** Wait 15 minutes and confirm the escalation fires and tags John.
4. React with 👀 on a second test and confirm the escalation does *not* fire.
5. Check the `AgentLog` row has a sane `DurationMs`.

```
POST {taasflow_Bot23WebhookUrl}
{"source_hint":"webhook","received_at":"2026-08-08T14:00:00Z",
 "raw":"New submission\nName: Test Lead\nPhone: (828) 555-0000\nEmail: t@example.com\nMessage: leaking roof, need someone today"}
```

That last message should come back with `urgency: "emergency"`. If it does not, the rubric did
not load.

## Gotchas

- **The Response must come first.** This run lives ~45 minutes because of the timers. A caller
  waiting on the final result times out at 120 seconds and retries — and every retry creates a
  duplicate lead, a duplicate card, and a duplicate escalation.
- **Reaction checking needs Entra HTTP, not plain HTTP.** The Teams connector has no
  "get reactions" action; the Graph message object does.
- A lead with no email skips the draft branch but still escalates. That is deliberate — the
  phone number is in the card and someone should be calling it.
- The Attio PUT is an upsert on email. A repeat enquiry from the same person updates rather than
  creating a second record, which matters more than it sounds like it does.
