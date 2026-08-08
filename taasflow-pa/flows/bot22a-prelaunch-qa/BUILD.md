# Bot 22a — Site Pre-Launch QA · BUILD

**Class:** `HYBRID`. PA owns the deterministic ~60%. The JS-rendered 40% is a Claude browser
session — `rubrics/site-qa-deep.md`.

## Run it today, before you build anything

The same checks exist as a CLI with a 36-test suite and no tenant requirement:

```bash
node scripts/bot22a-qa.mjs https://clientdomain.com --phone "+18285551234"
node scripts/bot22a-qa.mjs https://clientdomain.com --json      # machine-readable
node scripts/bot22a-qa.mjs https://clientdomain.com --teams     # paste into Teams
```

Exit code 1 on any FAIL, so it drops straight into CI or a pre-deploy hook. Point it at every
site you currently have live before you build the flow — the Highlander bug is a class of bug,
not an incident.

## Before you start

- `Clients.ProductionDomain` and `Clients.CanonicalPhone` filled for the client.
- `QA/{slug}/` folder exists.

## Build

1. New instant flow → **manual trigger (button)** with text inputs `url` and `client_slug`.
2. Get the client row; Compose the production host (falls back to the URL's own host, so a blank
   `ProductionDomain` never blocks a QA run).
3. A **Scope** containing three parallel HTTP GETs — `/sitemap.xml`, `/robots.txt`, `/`. No
   `runAfter` between them. Let the scope fail; the next step reads whatever came back.
4. **Inline code (JavaScript)** — all the checks. This mirrors `scripts/bot22a-qa.mjs`.
5. Teams card → RAID row → save the JSON report to `QA/{slug}/`.

Put the button on the PA mobile app. The moment you want this is standing in front of a laptop
at a launch meeting.

## What it catches

| Check | Fails when |
|---|---|
| sitemap | any `<loc>` is off the production host — **the Highlander bug**: 227 URLs on `western-wnc-dominate.lovable.app` |
| sitemap | `/sitemap.xml` returns HTML (a SPA catch-all route serving `index.html`) |
| sitemap index | children are off-host — the same bug one indirection deeper |
| robots | `Disallow: /` for `*`, or a `Sitemap:` on the wrong host |
| indexability | `<meta name="robots" content="noindex">` or an `X-Robots-Tag` header |
| title | missing, or a placeholder (`lovable`, `Untitled`, `Vite`, `React App`) |
| canonical | missing, or pointing at a preview host |
| NAP | homepage phone ≠ `CanonicalPhone` |

## The INCONCLUSIVE contract — the important part

On a client-rendered page, a raw GET sees the shell. This flow returns **INCONCLUSIVE** for
title/description/canonical in that case, never PASS.

That distinction is the entire reason this bot exists. The Highlander sitemap shipped because a
check looked like it passed. A tool that reports PASS for something it did not test is worse than
no tool, because it converts an unknown into a false certainty and closes the ticket.

A verdict of INCONCLUSIVE means: **the deep pass is required before launch.**

## Test it

```bash
node --test "tests/*.test.mjs"     # 36 tests, including the 227-URL Highlander case
```

Then run the flow against a known-good site (expect PASS) and a Lovable preview URL with a
production `ProductionDomain` set (expect FAIL naming the preview host).

## Gotchas

- **Keep the Node version and the Inline Code version in step.** The Node one has the tests.
  Change it first, port the change into the flow second.
- PA cannot execute JavaScript in a *fetched page* — Inline Code runs your code, not the site's.
  There is no configuration that makes step 4 see a rendered SPA.
- The RAID row is Bot 16's launch gate. It must read **22a passed + deep QA passed**. One half
  is not a launch.
