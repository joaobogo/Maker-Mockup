# Foundation data model — what Bots 18–25 read and write

Books 1–2 created most of this. Book 3 adds `Keywords`, three folders, and a handful of columns
on `Clients`. This file is the contract: if a column here is missing, the flow that needs it
fails loudly on its first run rather than silently skipping clients.

Site: `https://{tenant}.sharepoint.com/sites/TaaSFlow` (the `taasflow_SiteUrl` env var).

---

## List: `Clients` (extended by Book 3)

Existing from Book 1 — `Title`, `Slug`, `Active`, `AccountOwner` (Person), `Domain`.
Book 3 adds:

| Column | Type | Used by | Notes |
|---|---|---|---|
| `Type` | Choice: `local`, `national`, `ecom`, `internal` | 18, 19, 20 | The per-client loops filter `Type eq 'local'` |
| `ProductionDomain` | Single line | 22 | Bare host, no scheme: `highlanderroofingnc.com`. The sitemap check compares against this. |
| `GBP_PlaceID` | Single line | 18, 19 | Google `place_id`. Blank = client is skipped with a WARN row, never a crash. |
| `GBP_Name` | Single line | 20 | Exact profile name, for map-pack matching |
| `CanonicalPhone` | Single line | 22, 23 | Digits only, E.164 preferred. The NAP check normalises before comparing. |
| `AdsAccountID` | Single line | 21 | `123-456-7890`. Blank = no Ads Script expected. |
| `AdsIsLSA` | Yes/No | 21 | LSA accounts have no Scripts support — weekly Form path instead |
| `AttioCompanyID` | Single line | 23, 24 | Attio record id |
| `ApolloSequenceIDs` | Multi line | 24 | One id per line |
| `NotionRootPageID` | Single line | 25 | Scopes the Notion search when the question names a client |
| `Bot18_Enabled` … `Bot25_Enabled` | Yes/No | all | Per-client kill switch. Default Yes for `local`, No otherwise. |

> **Why a per-bot checkbox and not a single Active flag:** onboarding a client is staged. Ranks
> start week one, reviews start when you have the place_id, GBP posts start when the profile is
> claimed. One flag would force all-or-nothing.

## List: `Keywords` (new — Bot 20)

| Column | Type | Notes |
|---|---|---|
| `Title` | Single line | The keyword itself: `roofer near me` |
| `Client` | Lookup → Clients | |
| `City` | Single line | `Franklin`, `Sylva`, `Highlands`, `Cashiers` |
| `StateCode` | Single line | `NC`. Feeds the DataForSEO `location_name` as `{City},{StateCode},United States` |
| `Type` | Choice: `maps`, `organic` | Two different DataForSEO endpoints |
| `Active` | Yes/No | |
| `Priority` | Number 1–3 | 1 = money keyword; drop alerts on P1 go DM, P2/P3 go digest |

Indexed on `Client` — the per-client filter exceeds the 5,000-item threshold quickly once you
have ten local clients × 15 keywords × weekly history (history lives in Excel, not here, but the
list still grows as clients are added).

## List: `AgentState` (existing, Book 1 — the KV store)

| Column | Type | Notes |
|---|---|---|
| `Title` | Single line | The key. **Unique.** e.g. `reviews-highlander`, `ads-1234567890`, `apollo-cursor` |
| `Value` | Multi line (plain) | JSON blob. Keep under 100 KB — trim windows are per-bot (see below). |
| `UpdatedAt` | Date & Time | Set by every writer |

Keys Book 3 introduces:

| Key | Written by | Shape | Trim policy |
|---|---|---|---|
| `reviews-{slug}` | 19 | `{seen:[{id,rating,ts}], lastRun}` | Last 500 review ids |
| `ads-{accountId}` | 21 | `{days:[{date,cost,conversions,clicks,disapproved}]}` | Last 30 days |
| `apollo-cursor` | 24 | `{lastMessageTs}` | Single value |
| `gbp-archive-{slug}` | 18 | `{angles:[{date,angle,hash}]}` | Last 12 posts |
| `leads-{msgId}` | 23 | `{claimed:bool, postedAt, escalations:n}` | Deleted on claim |

> Bot 20 deliberately keeps **no** state key. Its "previous position" is read back out of
> `tblRanks` itself, so the report and the alert can never disagree about what last week was.

**Concurrency:** the KV store is read-modify-write. Every flow that touches it sets
`Concurrency Control = 1` on its Apply-to-each. Two clients updating two different keys is fine;
two runs of the same flow are not. Scheduled flows also set `Concurrency: 1` at trigger level.

## List: `RAID` (existing, Book 1)

Book 3 writes rows from Bots 18 (post published), 20 (rank drop), 22 (QA result). Contract:
`Title`, `Client` (lookup), `Type` (`Risk|Action|Issue|Decision`), `Status`, `Owner`, `Due`,
`Source` (the bot id — `bot22`), `Notes`.

## List: `AgentLog` (existing, Book 1)

Every Book 3 flow appends exactly one row per run per client:
`Bot`, `RunId`, `Client`, `Action`, `Status` (`ok|warn|fail|skip`), `DurationMs`,
`TokensIn`, `TokensOut`, `CostUSD`, `Message`.

`CostUSD` is what makes `docs/cost-model.md` a measurement instead of an estimate.

---

## Document library: `AgentFiles`

Folders Book 3 needs, created by the provisioning script:

```
AgentFiles/
  GBP-Queue/{slug}/pending/      bot 18 writes    {date}.html
  GBP-Queue/{slug}/posted/       human/Claude moves files here after posting
  Reviews/{slug}/pending/        bot 19 writes    {reviewId}.html
  Reviews/{slug}/sent/           moved after the response is posted
  QA/{slug}/                     bot 22 writes    {date}-{host}.html
  Reports/{slug}/                bots 12/20/24 file monthly artefacts here
```

The `pending/` → `posted/` move is the completion signal. Bot 18's Monday run reads
`posted/` for the last-6-posts archive; if a human never moves the file, the bot's de-dup
degrades but nothing breaks — and Bot 10 (Chaser) sees a stale `pending/` file and nags.

## Workbook: `Metrics.xlsx` (in `AgentFiles/`)

Three tables, created by `tools/make-metrics-workbook.py`:

- `tblRanks` — date, client, keyword, city, type, position, previous, delta, url
- `tblReviews` — date, client, rating, count, new_this_week, unanswered
- `tblAds` — date, account, cost, conversions, clicks, disapproved_count

Excel-as-database is deliberate: the Excel Online connector's *Add a row into a table* action is
free, and Bot 12's reports and the monthly summaries read it with one *List rows* call. A
SharePoint list would hit threshold limits inside a year.
