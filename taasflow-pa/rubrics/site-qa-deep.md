# Deep QA playbook — the 40% Bot 22a cannot see

Run when someone says **"deep QA {url}"** in Dispatch, and always before a site launches.
Bot 22a has already run; its JSON report is the input. Your job is everything that requires a
real browser with JavaScript executing.

This exists because a raw GET sees the shell. On a client-rendered site, `bot22a` returns
`INCONCLUSIVE` for title/description/canonical — that is a request for this pass, not a pass.

## Before you start

1. Read the `bot22a --json` report. Anything already `FAIL` there is confirmed; do not re-litigate.
2. Get `ProductionDomain` and `CanonicalPhone` from the Clients list.
3. Get the route list from `sitemap.xml`. If there is no usable sitemap, crawl the nav.

## The pass

### 1. Per-route metadata (the big one)
For **every** route in the sitemap, with JS enabled:

- `<title>` — present, unique across routes, ≤65 chars, not the homepage title repeated.
- `meta description` — present, unique, 50–160 chars.
- `rel=canonical` — present, **absolute**, on the production host, self-referencing (a route
  canonicalising to `/` is the second-most-common launch bug after the sitemap host).
- `<h1>` — exactly one, and not identical to the title.
- `og:title` / `og:image` — present, image resolves (fetch it, don't trust the tag).

Duplicate titles across routes is the finding that matters most here; it is invisible to
Bot 22a because Bot 22a only fetches the homepage.

### 2. Redirect behaviour
- `http://` → `https://` — one hop, 301.
- `www` ↔ apex — one hop, 301, consistent direction, matching the canonical.
- Trailing slash — consistent, no 301 chains longer than one hop.
- A known-dead URL → a real 404 status code, not a 200 "not found" page. Soft 404s let
  Google index infinite garbage.
- If the site replaced an older one: spot-check that the top 10 old URLs redirect to
  live equivalents rather than all landing on the homepage.

### 3. UTM integrity
- GBP links carry `utm_campaign=gbp_post` through to the analytics property.
- Redirects do not strip the query string — this silently breaks every attribution number
  in Bot 12's reports, and nobody notices for months.
- The form submission fires the conversion event, and the thank-you route is reachable
  directly without triggering a duplicate conversion.

### 4. Schema markup vs visible reality
- `LocalBusiness` present with name, address, phone, hours, `sameAs` → the GBP profile.
- **`AggregateRating` in schema must match the real rating on the profile.** Invented
  review counts are a manual-action risk and the client will not know they were added.
- `telephone` in schema === `CanonicalPhone` === the number rendered on the page ===
  the number on the GBP profile. Four places, one number.
- No `Review` schema for reviews the business did not collect on its own site.

### 5. Forms — the actual test
Submit the contact form with a real, traceable test value (`QA-{date}` in the message).
Then confirm all three:
1. The notification email arrives at the client's inbox.
2. **Bot 23 fires** and the lead card appears in `#leads` within five minutes.
3. The lead lands in Attio on the right pipeline.

A form that renders but does not deliver is the single most expensive launch defect there is,
and it is invisible to every static check in the fleet.

### 6. Rendering and performance sanity
- Core Web Vitals on mobile: LCP, CLS. Note them; do not tune them here.
- No console errors on the homepage and the two most important routes.
- Images: no 4000px hero being downscaled in CSS.
- The site works with an ad blocker on (a tracking script that blocks render is a real bug).

### 7. Accessibility floor
Not a full audit — the four that are both cheap and legally relevant: images have alt text,
form inputs have labels, focus is visible on keyboard tab, colour contrast on body text.

## Output

File to `AgentFiles/QA/{slug}/{date}-deep.html` and post the summary to the launch thread:

```
Deep QA — {domain} — {PASS | FAIL}
Routes checked: {n}
Blockers:  {things that must be fixed before launch}
Warnings:  {things to fix in week one}
Verified:  form → Bot 23 → Attio  ✓/✗
```

Then add the RAID row: `Launch QA {url}: 22a {result} + deep {result}` — that row is Bot 16's
launch-checklist gate, and no site ships without both halves green.

## Standing rule

If you cannot verify something, write "not verified" and why. A deep-QA report that quietly
omits the form test reads exactly like one where the form worked.
