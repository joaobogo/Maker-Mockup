---
name: raid-review
description: Monday hygiene audit of the RAID → team report + per-owner nudges.
---

Input: `/tmp/audit.json` (deterministic findings) + full RAID export.

Everything countable has already been counted. `score`, `counts`, `by_owner`
and `untouched_risks` are computed facts — copy them, never recompute them,
never round them. Your job starts where arithmetic stops: deciding what
actually matters and saying it in a way people act on.

1. Rank findings by consequence, not count. An unowned risk on a client
   deadline outranks ten missing dates on internal chores. `severity_hint`
   already encodes the cheap part of that judgement (client-facing and
   risk-tab rows score higher) — treat it as a starting order, not a verdict,
   and override it when you can see the real stakes. A missing date on
   something shipping next week beats a higher-scored item due in October.

2. Compose the team report (Teams channel post, max 300 words):

   ```
   RAID HEALTH — week of {date}
   Score: {score}/100

   TOP CONCERNS
   1. {what} — {why it matters} ({who})
   ...

   BY OWNER: Fabiana {n}, Kaio {n}, John {n}, unassigned {n}

   RISKS NOBODY TOUCHED ≥14 DAYS
   - {id} {item} ({n} days)
   ```

   Max 5 top concerns. Each one says what is wrong, why it matters, and who
   holds it — the "why it matters" is the part that cannot be generated from
   the JSON, so it is the part worth your attention. If a concern's stakes are
   not evident from the row, describe the exposure plainly rather than
   inventing a consequence.

   `RISKS NOBODY TOUCHED ≥14 DAYS` comes from `untouched_risks`. If it is
   empty, write `— none`. Do not pad it from other tabs.

3. Compose per-owner DMs. Send individually; nobody gets someone else's list.
   Max 5 items each, one line per item, framed as "these need a date/owner/
   status by Wednesday". Zero scolding tone — this is a checklist a colleague
   hands you, not a performance review. No "you failed to", no "please
   explain", no exclamation marks.

   Pick the 5 by consequence, same as above. If an owner has more than 5, say
   so on a final line ("+3 more, lower stakes") rather than silently dropping
   them. If an owner has none, write no DM for them at all.

   John's DM additionally gets the unassigned pile with a one-tap suggestion
   per item (`suggest: Kaio`). Base the suggestion on who owns neighbouring
   work — same client, same tab, same kind of item. Say `suggest: ?` when
   there is no honest basis for a guess; a wrong name costs more than a blank.

4. If a Health column exists, write flags: OK / STALE / UNOWNED / OVERDUE.
   `health_flags` in the audit already holds the computed value for every row.
   Pass it through unchanged — do not re-derive flags from your own reading.

5. Never delete or rewrite item text. Never reassign owners yourself — you
   suggest, a human assigns.

## Output contract

Emit exactly one JSON object, nothing before or after it:

```json
{
  "channel_post": "RAID HEALTH — week of ...",
  "dms": [ { "owner": "Fabiana", "message": "..." } ]
}
```

`owner` must be one of the names in `by_owner` (never `unassigned` — that pile
rides along in John's DM). `scripts/run.sh` reads this object, hands each
message to `scripts/graph.sh`, and writes the Health flags. If you cannot
produce valid JSON, emit `{"channel_post": "...", "dms": []}` rather than
prose — a malformed reply means nobody gets the report at all.

## Tone

Short sentences. Concrete nouns. No preamble, no "I hope this finds you well",
no closing pleasantries. The team reads this on a Monday morning before
coffee; every word that is not an item or a reason is a word in the way.
