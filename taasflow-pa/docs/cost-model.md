# Running cost — Bots 18–25

The book's whole-fleet figure is **≈ US$60–95/month**. This is the Book 3 half of that, derived
rather than asserted, so you can check it against `AgentLog.CostUSD` once the bots are running.

Assumption used throughout: **10 local clients**, 15 keywords each, 4 Google Ads accounts,
2 Apollo sequences, one Teams-active team.

## Fixed

| Line | Cost | Note |
|---|---|---|
| Power Automate Premium (one service account) | **US$15/mo** | The only licence. Covers the HTTP and Entra-HTTP connectors across all 25 bots. |
| SharePoint, Teams, Excel Online, Forms, Outlook | $0 | Included in M365 |
| Google Ads Scripts, webhooks, RDAP | $0 | |
| Notion API | $0 | |
| Attio API | $0 | Included in the plan |
| Apollo API | $0 | Included in the plan |

## DataForSEO (Bots 19 + 20)

| Use | Volume/month | Unit | Cost |
|---|---|---|---|
| Bot 20 ranks | 150 keywords × 4.3 weeks = **645** | ~$0.002 (live advanced) | **≈ $1.30** |
| Bot 19 reviews | 10 clients × 30 days = **300** | ~$0.002 (task-based, depth 50) | **≈ $0.60** |
| Headroom for re-runs and new clients | | | ~$2 |
| **Subtotal** | | | **≈ US$4/mo** |

The book's US$10–20 line is conservative, and correctly so — it assumes deeper crawls and more
clients. The number that moves it is keyword count, and it moves linearly: another local client
at 15 keywords costs about **$0.13/month** to track.

## Claude API

Priced with the fleet's model split — Haiku for volume, Sonnet for judgement.

| Call | Frequency | Model | Tokens in / out | Monthly |
|---|---|---|---|---|
| 18 GBP posts | 10 clients × 4.3 wk = 43 | Sonnet | ~3k / ~800 | ~$0.8 |
| 19 review handler | ~60 runs with new reviews | Sonnet | ~4k / ~1.5k | ~$1.6 |
| 20 monthly summary | 10 | Sonnet | ~15k / ~500 | ~$0.5 |
| 21 ads context | ~20 alerts | Haiku | ~4k / ~300 | ~$0.03 |
| 23 lead parser | ~300 leads | Haiku | ~1.5k / ~300 | ~$0.25 |
| 24a reply classifier | ~200 hourly batches | Haiku | ~3k / ~600 | ~$0.4 |
| 24b weekly stats | 4.3 | Sonnet | ~6k / ~400 | ~$0.1 |
| 25 librarian | ~150 questions | Sonnet | ~12k / ~600 | ~$6.5 |
| **Book 3 subtotal** | | | | **≈ US$10/mo** |

Books 1–2 carry the rest of the book's $30–60 line — Bot 2's daily brief and the two daily Opus
calls are most of it.

**Bot 25 is the largest single line here**, because it sends 20 search results as context on every
question. If it grows past a few dollars a week, cut `size` in the Graph query from 15 to 8 before
you touch anything else — recall barely moves and the input token count halves.

## Book 3 total

| | |
|---|---|
| DataForSEO | ≈ $4 |
| Claude (Book 3 share) | ≈ $10 |
| Everything else | $0 |
| **Book 3 marginal cost** | **≈ US$14/month** |

Against the PA Premium seat that the whole fleet already needs, Book 3's eight bots add roughly
**fourteen dollars a month**. The book's ≈US$60–95 whole-fleet figure holds.

## What actually makes this drift

In rough order of how much damage each does:

1. **A Claude call inside an Apply-to-each.** One call per *item* instead of one per *client* is
   how a $2 line becomes a $200 line. Every rubric in this kit is written to take a batch; keep it
   that way, and grep for `Http` actions nested inside `Foreach` before you ship a change.
2. **A retry storm.** An action with `retryPolicy count: 3` inside a 150-iteration loop is 450
   calls on a bad afternoon. The definitions cap retries at 3 and use exponential backoff.
3. **Bot 19 losing its cursor.** If `AgentState` is wiped, the next run treats every review as new
   and drafts responses for all of them. It costs a few dollars and floods a channel — recoverable,
   but check the state row exists before assuming a quiet morning is good news.
4. **Cold-start Apollo.** Bot 24's cursor falls back to a *two-hour* window, not "everything", for
   this reason.

## Measuring it rather than trusting this page

Every flow writes `TokensIn`, `TokensOut` and `CostUSD` to `AgentLog`. One pivot over that list
gives real per-bot spend. If a bot's real cost is more than double the row above, it is doing
something per-item that was meant to be per-batch — that is the bug to look for, and it is nearly
always a call that moved inside a loop.
