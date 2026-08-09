---
name: account-intel
description: A full picture of one client — commercials, delivery, health and what to do about it this week.
tier: read
---

# Account intel

Input: a client key or name.

## Gather

1. `memory roster` — domains, channel, owner, SharePoint folder.
2. `raid read_rows` on all three tables filtered to the client.
3. `attio find_record` + `attio call_notes` — stage, value, last touch.
4. `graph search_mail` — last 60 days with their domains; read the two most
   recent threads properly.
5. `graph search_chats` — their channel, last 30 days.
6. `graph search_files` — anything filed for them recently.
7. `memory recall` scoped to the client.
8. `dns check` on their domain if they have one under `watch`.

## Output

```
<Client> — <one-line verdict: healthy / drifting / at risk, and why>

Commercials
• Stage <stage>, <value> — last moved <date>. <what's blocking the next step>

Delivery
• <what we owe them>: <item>, due <date>, owner <who>, <on track / late>
• <what they owe us>: <item>, asked <date>, <N> days waiting

Signal
• <the tone/pattern from mail and chat — slower replies, new people, scope
  creep — with the evidence>

Do this week
1. <action, owner, by when>
2. <action, owner, by when>
```

Rules:

- The verdict goes first and must be defensible from the bullets under it.
- "At risk" needs a reason with a date attached, not a feeling.
- Anything you could not check goes in a final "Couldn't see" line.
- Read-only: propose actions, don't take them.
