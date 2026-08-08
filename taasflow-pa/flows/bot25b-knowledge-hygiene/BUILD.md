# Bot 25b — Knowledge hygiene digest · BUILD

**Class:** `PA_PLUS_KEY` · Separate flow from the ask flow. Fridays 17:00.

## Build

1. Recurrence, Fridays 17:00.
2. Two reads **in parallel**:
   - Entra HTTP → Graph `/search/query` for `driveItem` modified in the last 7 days, size 100.
   - SharePoint → `AgentLog` rows where `Bot eq 'bot25' and Action eq 'knowledge_gap'`.
3. **Inline code** groups files by top-level client folder and collects the week's gaps.
4. DM the digest to John.
5. Log.

## The two halves, and which one matters

**What changed** is the easy half: "23 files changed: Highlander 9, ESL 6…". Useful ambient
awareness, low effort.

**What nobody could answer** is the half that compounds. Every `knowledge_gap` row is a question
someone asked that the company's own documentation could not answer. Each one is a short SOP away
from never being asked again — and next week's Librarian gets better for free because Bots 7 and
12 keep filing recaps and reports into the same folders.

That is the whole mechanism: nobody ever "does knowledge management", and the answers get better
every week anyway.

## The zero-files check

If the Graph search returns nothing, the digest says so explicitly and the `AgentLog` status is
`warn`, not `ok`.

An empty result from an account that has lost read access looks exactly like a quiet week. Only
one of those is good news, and the difference matters enormously — because a blind Librarian
answers **"not documented"** with total confidence, and everybody believes it.

## Optional: the permissions sweep

Add `GET /drives/{id}/items/{id}/permissions` per recent file and flag anything shared outside
the org — SharePoint as a control layer, made real.

Two cautions before you turn it on:

- It is one call per file. At 100 files a week that is fine; scope it to client folders rather
  than the whole tenant before it is not.
- It only sees what the service account sees. If it reports "nothing shared externally" because
  it was blind, that is worse than not running it. Report the count of files actually checked
  alongside the finding, so the number is interpretable.

## Gotchas

- Graph's `lastModifiedTime>` KQL syntax is fussy about date format; `yyyy-MM-dd` works.
- The folder-grouping regex assumes the standard `/Shared Documents/{Client}/…` layout. Adjust it
  if your library root is named differently, or every file lands in `other`.
- Friday 17:00 is deliberate: late enough to catch the week, early enough that someone still
  reads it.
