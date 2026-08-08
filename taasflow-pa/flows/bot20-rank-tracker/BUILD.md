# Bot 20 — Rank Tracker · BUILD

**Class:** `PA_PLUS_KEY` (DataForSEO) · **Build this first in Month 2** — it is the only bot whose
value compounds with elapsed time. A history you start today is worth more in March than one you
start in February.

## Before you start

- `Keywords` list exists. Seed it: `foundation/seed/highlander-keywords.csv` is a worked example
  (3 keywords × 4 towns + 3 organic = 15 rows, which is the right order of magnitude per client).
- Each client has `ProductionDomain` (organic matching) **and** `GBP_Name` (map-pack matching).
  Both blank means every position comes back 0.
- `Metrics.xlsx` with `tblRanks`.
- Rubric: `rubrics/rank-movement.txt` → `rubric_rank_movement` (monthly summary only).

## Build

1. Recurrence, Mondays 06:00.
2. `dfsAuth` variable, `drops` array variable.
3. Get `Keywords` (Active), get `Clients` (Active + Bot20_Enabled) — **once each**, matched
   in-memory. Per-keyword lookups would be 150 extra SharePoint calls.
4. Get last week's rows from `tblRanks` in one Excel read (`date ge today-10`).
5. Apply to each keyword, **concurrency 1** (see Gotchas).
6. HTTP → `serp/google/maps/live/advanced` or `.../organic/live/advanced` by `KwType`,
   `device: mobile`, `depth: 20`.
7. Filter array over results for our domain / profile name → `rank_absolute`, else 0.
8. Add row to `tblRanks` with `position`, `previous`, `delta`.
9. Condition: drop ≥5, or fell out of the maps 3-pack → append to `drops`.
10. After the loop: one DM per owner (not per keyword), then the first-Monday Claude summary.

## Test it

1. Seed three keywords for one client and run manually.
2. Check `tblRanks` has three rows with `previous = 0` (first week — expected).
3. Run again the same day. `previous` should now be populated from the earlier rows, and `delta`
   should be 0. If `previous` is still 0, the Excel date filter is wrong.
4. Edit one row's `position` in the workbook to a much better number, re-run, and confirm the
   drop DM fires.

## Gotchas

- **The keyword loop is sequential on purpose.** Appending to an array variable inside a
  concurrent Apply-to-each drops writes in Power Automate. A missing rank-drop alert is a silent
  failure; a Monday run that takes ten minutes instead of two is not a problem at 06:00.
- **`position = 0` means "not in the top 20", never blank.** A blank makes every downstream
  average quietly wrong, and nobody notices for a quarter.
- **Deltas involving a 0 are recorded as 0.** "Fell from 3 to nowhere" is a drop *event*, not a
  −17. The 3-pack condition catches it; the arithmetic should not pretend to measure it.
- **`device: mobile`.** Local search is mobile. Tracking desktop flatters the report and misleads
  the client.
- This bot keeps **no** `AgentState`. Last week's position comes out of `tblRanks` itself, so the
  alert and the report can never disagree about what last week was.
- Watch for keywords that return 0 *every* week. That is almost always a `GBP_Name` that does not
  exactly match the profile, not a client who ranks nowhere.
