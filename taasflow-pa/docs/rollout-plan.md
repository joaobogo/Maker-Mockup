# Rollout plan

Book 3's bots are the Month-2 column of the full-fleet plan. Books 1–2 build the spine; nothing
here works well without it, and two things here do not work *at all* without it.

## Where Book 3 sits

| Phase | Build | Why then |
|---|---|---|
| Week 1 | Foundation · Bot 6 DNS · Bot 1 RAID Updater · Bot 2 Brief | Monitoring, capture, visibility |
| Week 2 | Bot 3 · Bot 4 · **Bot 23 Lead Speed** · Bot 9 Triage | Revenue-touching. 23 pays for the program by itself. |
| Week 3 | Bot 7 · Bot 8 · Bot 10 · Bot 14 | Kills the falls-through-cracks failures |
| Week 4 | Bot 12 · Bot 11 · Bot 16 · Bot 17 · Bot 15 | Client-facing polish + onboarding |
| Month 2 | Bot 5 · **19 · 20 · 21 · 24 · 25 · 18 · 22** | Externals, analytics, knowledge |

**Bot 23 moves up to Week 2.** It is the only Book 3 bot that is pure PA, and speed-to-lead is the
highest-ROI automation in the fleet. Everything else in this book waits for Month 2 because it
needs an API key, a browser, or data that does not exist yet.

## Hard dependencies

| Build this | Only after | Because |
|---|---|---|
| 24 Apollo | 23 Lead Speed | 24 POSTs warm replies into 23's webhook. Without it, positives go nowhere. |
| 21 Ad Watchdog | 1 RAID Updater | Its whole value is telling an expected spike from a problem, using RAID context. |
| 19 Reviews | 12 Reports | The rating rollup exists to make reports cite real numbers. |
| 20 Ranks | Clients seeded with `ProductionDomain` + `GBP_Name` | Position matching has nothing to match on otherwise. |
| 18 GBP | 1 RAID Updater | Posts are grounded in completed work. Without RAID, every post is generic — which is the failure mode the rubric exists to prevent. |
| 25 Librarian | 7 Meeting→Tasks, 12 Reports | Those file the recaps that give the Librarian something to find. |

Bot 22a has no dependencies and takes an afternoon. Build it the first time a site is close to
launch — and run `scripts/bot22a-qa.mjs` today, before you build anything, because it needs no
tenant at all.

## Order within Month 2

1. **20 Rank Tracker** — first, because it is the only bot whose value grows with elapsed time.
   A rank history you start in week one is worth more in March than one you start in February.
   Seed `Keywords` the same day.
2. **19 Review Sentinel** — same DataForSEO key, so the second one costs nothing to add.
3. **21 Ad Watchdog** — a 15-minute paste per Ads account.
4. **23's Apollo feeder (24a)** — assuming 23 is already live from Week 2.
5. **25 Librarian** — last of the API bots. It gets better on its own from week one; it does not
   get better from being built earlier.
6. **18 and 22** — the hybrids. Build them when there is a human rhythm to attach them to:
   a Monday content review, and a launch checklist.

## Week-one checks after each bot goes live

Every bot in this book has exactly one failure mode worth watching in its first week:

| Bot | Watch for | Where |
|---|---|---|
| 18 | Repeated angles, or `flag_thin_week` firing every week | AgentLog `bot18 repeat angle` |
| 19 | Drafts piling in `pending/` — the queue is a queue, not an outbox | `Reviews/{slug}/pending/` |
| 20 | Keywords returning position 0 every week (bad match, not bad ranking) | `tblRanks` |
| 21 | Silence. No payload for two days means the Ads Script broke, not that spend was normal. | AgentLog `bot21` |
| 22 | Nothing — it only runs when invoked | — |
| 23 | Escalations that fire because nobody reacts, rather than because nobody claimed | AgentLog `bot23` |
| 24 | `unsubscribe` classified as `objection` | Growth channel |
| 25 | `not_documented: true` on questions that *are* documented — a permissions problem, not a knowledge gap | AgentLog `bot25 gap` |

That last one is the sharpest. If the service account cannot see a folder, the Librarian reports
"not documented" with total confidence. Check its first ten answers against something you know
exists.

## The two-week review

After Month 2, before adding anything else, read `AgentLog` and answer three questions:

1. Which bot has the most `fail` rows? Fix or delete it — a bot nobody trusts is worse than no bot.
2. Which bot has produced output nobody acted on? That is a bot to switch off, not tune.
3. What is `CostUSD` actually summing to? Compare against `docs/cost-model.md`.

The fleet's value is that nothing is forgotten. A bot generating unread output is not adding to
that — it is spending attention, which is the one budget that matters.
