# Bot 21 — Ad Watchdog · BUILD

**Class:** `PA_PLUS_KEY` (no external key — a Google Ads *Script* pushes to a webhook)

## Why not the Google Ads API

Developer-token bureaucracy: an application, a review, a basic-access tier that throttles you, and
an OAuth app to maintain. A Google Ads Script is copy-paste, runs inside the account, needs no
approval, and can be scheduled in the same UI. For "tell me when something looks wrong", the
script wins outright.

## Before you start

- `taasflow_Bot21Secret` — invent a long random string. The webhook URL sits in plain text inside
  every Ads account, so the secret is the second factor.
- `taasflow_AdsOwner` — who gets the DM.
- `Metrics.xlsx` with `tblAds`.
- Rubric: `rubrics/ads-context.txt` → `rubric_ads_context`.

## Build

1. New instant flow → **When an HTTP request is received**, paste the trigger schema. Save, copy
   the URL into `taasflow_Bot21WebhookUrl`.
2. First action: reject a bad secret with a 401 + Terminate. Then Response 202.
3. Read `AgentState` `ads-{account_id}`.
4. **Inline code (JavaScript)** action — the threshold maths. Power Automate has no `sum()` over
   an array; five lines of JS beats an Apply-to-each accumulator on both speed and correctness.
5. Create-or-patch the state row (30-day window).
6. Add the `tblAds` row.
7. Condition on `alert` → pull 14 days of RAID → one Haiku call → DM the ads owner.
8. Log.

## Install the script

Per account: **Tools & Settings → Bulk Actions → Scripts → + New**, paste
`scripts/bot21-google-ads-script.js`, set `WEBHOOK_URL` and `SHARED_SECRET`, Authorize, Preview,
then schedule **Daily 07:00**.

Past ~4 accounts, install it once on the MCC instead with `IS_MCC = true`. One script, one
schedule, every account — rather than N copies drifting out of sync.

## Test it

1. In the Ads Scripts editor, click **Preview**. The log prints the payload without sending.
2. Set the webhook and run once. Confirm a `tblAds` row appears.
3. Send a hand-made payload with `"cost": 9999` to force a spike, and confirm the DM fires and
   the context sentence references a real RAID row (or correctly says nothing explains it).
4. Send one with a wrong secret and confirm a 401.

## Thresholds (all deterministic — no model involved)

| Trigger | Rule |
|---|---|
| `cost_spike` | cost ≥ 130% of the 7-day average |
| `cost_collapse` | cost ≤ 50% of the average — **highest severity** |
| `conversion_drop` | conversions ≤ 60% of average, and the average is ≥ 2 |
| `disapproval` | any disapproved ad in an enabled campaign |
| `zero_impressions` | an enabled campaign served nothing yesterday |

Nothing fires until there are **3 days of baseline**. A 30% spike against a two-day average is
noise, and a bot that cries wolf in week one never gets read in week four.

## Gotchas

- **Cost collapse outranks cost spike.** A paused campaign, an exhausted budget, and a failed
  card all look like a cheap day on a dashboard, and cost far more than any overspend.
- Yesterday's conversions are always incomplete for a considered purchase. The payload carries
  `conversion_lag_warning`, and the rubric is told to soften accordingly.
- **Silence is a failure mode.** Two days with no payload means the script broke — not that spend
  was normal. Bot 10 should chase a missing `bot21` `AgentLog` row.
- LSA accounts (Luke's) have no Scripts support: a weekly Form posts `kind: "lsa_weekly"` to the
  same webhook, checked against a 4-week average. A worse instrument, and still the difference
  between catching a dead account in seven days versus at the monthly review.
