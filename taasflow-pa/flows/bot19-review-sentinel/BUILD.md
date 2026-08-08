# Bot 19 — Review Sentinel · BUILD

**Class:** `PA_PLUS_KEY` (DataForSEO or Outscraper)

## Before you start

- Every local client has `GBP_PlaceID` filled. Get it from the Places API "Find Place" endpoint,
  or from the GBP URL. The flow's OData filter excludes clients without one, so a missing id is
  a silent skip — check the count in `AgentLog` against your client list on day one.
- `Metrics.xlsx` exists with `tblReviews` (run `tools/make-metrics-workbook.py`).
- `Reviews/{slug}/pending/` and `sent/` folders exist (the provisioning script makes them).
- Rubric: `rubrics/review-handler.txt` → `rubric_review_handler`.

## Why not the Google Places API

It returns five reviews. Not five new — five, total, chosen by Google. You cannot diff against
that, so you cannot catch "a new 1-star arrived overnight", which is the only thing this bot is
for. DataForSEO at depth 50 costs about $0.002 a call.

## Build

1. Recurrence, daily 08:00, your timezone.
2. Initialize `dfsAuth` = `Basic @{base64(concat(login,':',password))}`. Never store the
   pre-encoded header — rotating a password should be a one-field change.
3. Get items from `Clients` with the filter in the definition.
4. Apply to each, **concurrency 3** (DataForSEO allows 30; three is polite and plenty).
5. `task_post` → Delay 90s → `task_get`. Retry policy fixed ×5 at 60s covers slow tasks.
6. Read `AgentState` `reviews-{slug}` → Compose seen ids → **Filter array** for new ones.
7. Condition on `length(new) > 0`. On most mornings this is false and the run ends here.
8. Pull recent `Done` RAID rows, then **one** Claude call for the whole batch.
9. Create one file per draft in `pending/`, DM the account owner, add the `tblReviews` row.
10. Write the cursor back — **last**, after the drafts are filed.

## Test it

1. Point one client at a real `place_id` and run manually. First run marks everything seen and
   drafts nothing — that is correct, not a failure.
2. Manually delete one id from the `AgentState` JSON and re-run. That review should come back as
   new, with a draft in `pending/`.
3. Read the draft for a 1-star. If it argues with the reviewer, the rubric did not load.

## Gotchas

- **The cursor is written last, on purpose.** If the Claude call fails, the cursor stays put and
  tomorrow re-processes. The alternative — advancing the cursor first — silently loses a 1-star
  review, which is the exact event this bot exists to catch.
- **One call per client, not per review.** The rubric takes an array. Moving that HTTP action
  inside a per-review loop is the single most expensive mistake available in this kit.
- 1–3★ always DMs. Never route those to a digest — Book 3 says 48h SLA and a digest read at 5pm
  has already spent a third of it.
- The `sent/` folder is not decoration: Bot 10 (Chaser) reads `pending/` and nags on anything
  older than 48 hours. If nobody moves files, the chaser becomes noise and gets muted.
- Outscraper swap: replace `Request_reviews` + `Fetch_reviews` with its single sync call and map
  `review_id`. Nothing downstream changes.
