# Bot 25 — Knowledge Librarian · BUILD

**Class:** `PA_PLUS_KEY` (Notion; Graph is included in M365)

## Before you start

- A dedicated `#ask` Teams channel.
- `taasflow_NotionApiKey`, and the Notion integration **shared into** the relevant Notion pages —
  a Notion integration sees nothing by default, and the failure is silent.
- The service account has read access to the client folders. **This is the check that matters**
  (see Gotchas).
- Rubric: `rubrics/librarian.txt` → `rubric_librarian`.

## Build the ask flow

1. Trigger: Teams **When keywords are mentioned**, keyword `ask:`, scoped to `#ask`.
2. Compose the question — strip the `ask:` prefix.
3. Two searches **in parallel** (no `runAfter` between them):
   - **HTTP with Microsoft Entra ID** → `POST /v1.0/search/query`,
     `entityTypes: ["driveItem", "chatMessage"]`, `size: 15`. One call covers SharePoint,
     OneDrive and Teams.
   - **HTTP** → Notion `/v1/search`, sorted by last-edited.
4. **Inline code** normalises both result shapes into one array, and sorts documents above chat
   messages. That ordering is load-bearing: the rubric treats a SOP as what the company decided
   and a chat message as what one person said once.
5. One Sonnet call with `rubric_librarian`.
6. Reply **in the thread**, with the source count and confidence in a footnote.
7. Log — and when `not_documented`, log it as a **gap**, which is how this bot compounds.

## Build the Friday hygiene flow

Separate flow, Fridays 17:00:
- Graph: files modified this week across client folders → digest to John
  ("23 files changed: Highlander 9, ESL 6…").
- The week's `bot25 gap` rows from `AgentLog` — the questions nobody's documentation could answer.
  That list is the actual work item.
- Optional: `GET /drives/{id}/items/{id}/permissions` on recent files → flag anything shared
  outside the org.

## Test it

1. `ask: how do we normally handle a client asking for a refund?`
2. Verify **every** claim in the answer has a link, and that the links resolve.
3. Ask something you know is undocumented. It must return "Not documented — closest matches:".
   An answer that sounds plausible and cites nothing means the rubric did not load, and the bot
   is now a liability rather than a librarian.
4. Ask something documented in two places with different answers — check it surfaces the conflict
   and the newer date rather than silently picking one.

## Gotchas

- **The permissions trap.** If the service account cannot see a folder, the Librarian answers
  "not documented" with complete confidence. That is indistinguishable, to the reader, from the
  document not existing. Check the first ten answers against things you *know* are written down,
  before anyone starts trusting it.
- Same trap on the Notion side: an integration with no pages shared into it returns an empty
  result set, not an error.
- **Cost control:** this is the most expensive Book 3 bot, because it sends 20 results as context
  on every question. If it grows, cut Graph `size` from 15 to 8 before touching anything else —
  recall barely moves and input tokens halve.
- Graph search relevance is not great for natural-language questions. Keyword-ish questions work
  better; consider having the flow extract 3–5 keywords before searching if quality disappoints.
- The permissions sweep only sees what the service account sees. A sweep that reports "nothing
  shared externally" because it was blind is worse than no sweep — say so in the digest.
