# TaaSFlow PA Fleet — Book 3 Build Kit (Bots 18–25)

Marketing, Growth & Knowledge. This directory is the *buildable* form of PA Build Book 3:
schemas you can provision, prompts you can paste, flow definitions you can import, and two
scripts that run today with no Microsoft tenant at all.

Books 1–2 (Bots 1–17) are referenced but not re-specified here. Where Book 3 depends on
something from them (Clients list, `AgentState`, `AgentLog`, RAID list, Bot 23's webhook),
this kit defines the **contract** it needs — see `foundation/`.

---

## What's here

| Path | What it is | Runs today? |
|---|---|---|
| `foundation/` | SharePoint schemas, PnP provisioning script, environment-variable map, shared connector notes | Provisioning needs a tenant |
| `rubrics/` | The Claude prompt rubrics named in the book (`gbp-posts.txt`, `review-handler.txt`, `librarian.txt`, …) — paste-ready | ✅ text |
| `flows/` | One folder per bot: `definition.json` (Logic Apps / PA schema) + `BUILD.md` — prerequisites, click-path, test procedure, gotchas | Import needs a tenant |
| `scripts/bot21-google-ads-script.js` | Bot 21's Google Ads Script, hardened past the book's 15-line sketch | ✅ paste into Ads |
| `scripts/bot22a-qa.mjs` | Bot 22a's deterministic QA checks, as a real CLI | ✅ `node scripts/bot22a-qa.mjs <url>` |
| `tools/make-metrics-workbook.py` | Builds `Metrics.xlsx` with `tblRanks` / `tblReviews` / `tblAds` tables for Bots 19–21 | ✅ `python3` |
| `tools/validate.mjs` | Validates every flow definition + rubric + schema in this kit | ✅ `node tools/validate.mjs` |
| `docs/` | Rollout plan, cost model, ownership matrix, the honest capability table | ✅ |

## Quick start (no tenant needed)

```bash
npm run check                                    # validate the kit, then run the test suite
npm run qa -- https://clientdomain.com           # Bot 22a against a real site
npm run workbook -- --sample                     # writes build/Metrics.xlsx
```

## Deploy order (with a tenant)

1. `foundation/provision-sharepoint.ps1` — lists, columns, folders, the two libraries.
2. `foundation/environment-variables.md` — create the PA environment variables / connection
   references *before* importing any flow; every definition references them by name.
3. Import flows in this order (later ones POST into earlier ones):
   `bot23` → `bot19` → `bot20` → `bot21` → `bot24` → `bot24b` → `bot25` → `bot25b` →
   `bot22a` → `bot18`.
   Ten flows for eight bots: 24 and 25 each split into an event-driven half and a weekly half,
   because a Friday report failing should never be able to break hourly reply routing.
4. Paste `scripts/bot21-google-ads-script.js` into each Google Ads account with the webhook
   URL that `bot21` generated on first save.
5. Seed `Keywords` (Bot 20) and `Clients.GBP_PlaceID` (Bots 18/19) — `foundation/seed/` has
   the Highlander rows as a worked example.

## The honest capability line

Book 3 is where Microsoft connectors thin out. This kit keeps that honesty structural — every
bot folder declares one of:

- `PURE_PA` — no external key, no human in the loop for the mechanism (Bot 23).
- `PA_PLUS_KEY` — needs an external API key (Bots 19, 20, 21, 24, 25).
- `HYBRID` — PA prepares and queues, a human or a Claude browser session executes (Bots 18, 22).

Nothing here pretends a HYBRID bot is green. `docs/ownership-matrix.md` is the one-page version.

## Conventions used throughout

- **Idempotency:** every scheduled flow reads a cursor from `AgentState` and writes it back only
  on success. Re-running a flow the same day is a no-op, not a double-post.
- **Client loop:** every per-client flow filters `Clients` on `Active eq 1` and the bot's own
  gate column (e.g. `Bot20_Enabled`), so switching a bot off for one client is a checkbox.
- **Draft, never send:** anything client-facing lands in a `pending/` folder or a Drafts item.
  Bots 18, 19 and 24 all queue; a human or a Dispatch session sends.
- **Every run logs:** one `AgentLog` row per run per client — bot, status, duration, token cost,
  message. Bot 15's workload report and the cost model in `docs/cost-model.md` both read it.
