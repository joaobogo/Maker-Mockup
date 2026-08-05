# TaaSFlow Buyer Intent Queue

An account-first intent engine. It finds companies with a **verified** hiring
problem, then picks the right buyer inside them — rather than scoring LinkedIn
profiles and hoping a company sits behind them.

The engine mirrors TaaSFlow's own operating model: evidence first, subscription
economics, and a shortlist you can act on rather than a list you have to
re-qualify.

```
python3 -m taasflow_intent --as-of 2026-08-05 run \
    --accounts data/sample_accounts.json --dry-run --verbose
```

```
TaaSFlow Buyer Intent Queue — 2026-08-05
6 accounts evaluated · 1 delivered · 0 to review · 2 below threshold · 3 rejected

  Tier A  Acme Technologies (acme.io)  fit 98 / intent 93 / confidence 95  → Jane Smith
      · 18 verified openings, up from 6 last month
      · 6 roles have been open 45+ days
      · 2 roles have been reposted
      · Openings span DE, GB, US
  [BELOW THRESHOLD] globex.com: Internal recruitment team recently expanded and no aged roles suggest overflow
  [REJECTED] northwind.com: Hiring freeze in effect
  [REJECTED] latticelabs.ai: No verified active vacancies; postings appear on aggregators but not on the company website
  [REJECTED] talentbridge.io: Recruiting agency in a buyer campaign; route to the staffing partner queue instead
```

Five of six accounts were held back, and each one says why. That is the system
working, not failing.

---

## Why three scores instead of one

A single "87/100" hides the difference between a perfect-fit company with no
current need and an actively hiring company outside TaaSFlow's market. Both
average out to something respectable. So the engine keeps them apart, and a
lead reaches Teams only when **all three** clear their bar:

| Score | Question | Threshold |
| --- | --- | --- |
| ICP Fit | Could this company realistically buy and benefit? | 80+ |
| Current Intent | Is there a reason it may buy *now*? | 65+ |
| Evidence Confidence | Can we substantiate the conclusion? | 80+ |

Thresholds are per segment (`SegmentConfig.thresholds`), so enterprise can hold
a different bar than Series A–C without a second codebase.

### Weights

Exactly the model in the brief. The totals are asserted at import time, so a
careless edit fails loudly instead of quietly redefining what a score means.

<table>
<tr><th>ICP Fit — 100</th><th>Intent — 100</th><th>Confidence — 100</th></tr>
<tr><td valign="top">

| Factor | Weight |
| --- | --- |
| Company size / stage | 15 |
| Geography | 10 |
| Target industry | 10 |
| Hiring model fit | 20 |
| Roles we can fill | 15 |
| Expected value | 15 |
| Buyer authority | 15 |

</td><td valign="top">

| Signal | Max |
| --- | --- |
| First-party activity | 25 |
| Verified openings | 20 |
| Hiring acceleration | 15 |
| Aged / repeated roles | 15 |
| Capacity gap | 10 |
| Recent trigger | 10 |
| Buyer activity | 5 |

</td><td valign="top">

| Factor | Weight |
| --- | --- |
| Direct, authoritative source | 30 |
| Recency | 25 |
| Identity match | 20 |
| Second-source corroboration | 15 |
| No contradictory evidence | 10 |

</td></tr>
</table>

**One deliberate refinement.** First-party activity is worth 25 points, but the
brief is equally clear that net-new accounts must be able to qualify. Those two
requirements only coexist if the threshold means the same thing for both, so
intent is scored out of the points that were *achievable*: an account with no
first-party tracking data is scored out of 75 and the card says so
(`ScoreCard.available_points`). First-party activity still dominates the
ranking — it remains the single largest factor an account can earn.

---

## Pipeline

```
disqualify → verify hiring → build committee → score → validate → rank → cap → deliver
```

Nothing is scored before the hard exclusions run, and no person is ranked
before their account has qualified.

| Module | Responsibility |
| --- | --- |
| `models.py` | Domain vocabulary: accounts, signals, evidence, score cards |
| `config.py` | Segments, weights, thresholds, capabilities, delivery policy |
| `hiring.py` | Job data → verified hiring facts (dedupe, active check, ageing, acceleration) |
| `signals.py` | Tier 1–5 registry, expiry, event de-duplication |
| `disqualifiers.py` | Hard exclusions: reject vs quarantine |
| `committee.py` | Title classification, buyer selection, one committee per account |
| `scoring.py` | The three scores, each factor with its own explanation |
| `validation.py` | Two-stage AI validation contract + eight adversarial checks |
| `evidence.py` | The lead dossier and its completeness rules |
| `pipeline.py` | Orchestration for one cycle |
| `snapshots.py` | Job-posting history: what is confirmed active, and the real baseline |
| `sources/apollo.py` | Apollo client, mappers, credit budget, the cheap gate |
| `sources/linkedin.py` | Brand engagement, Sales Navigator exports, activity log |
| `delivery/` | Adaptive Card + Power Automate webhook |
| `feedback.py` | Outcomes, quality metrics, weight recalibration |
| `store.py` | Delivery history and suppression |

### Hiring facts are verified, not asserted

* An opening counts as **active** only when confirmed — by its own
  application page, or by surviving consecutive provider pulls (see
  [snapshots](#snapshots-replace-the-careers-page-check)). Unconfirmed
  postings are recorded, never counted.
* Duplicates are consolidated by requisition id, then by title + location. The
  earliest sighting wins, so ageing is not reset by a re-crawl.
* Aggregator postings that the company's own site does not carry are dropped.
* Acceleration compares *what was open 30 days ago* to what is open now,
  preferring an observed baseline over a reconstructed one. With no usable
  baseline the change is `None` rather than an invented percentage.

### One event scores once

A funding round, the hiring spike it caused, the "we're growing" post and
twenty new positions are usually **one** event. Signals carry an `event_key`;
`group_events()` picks the strongest as the scoring primary and demotes the
rest to corroboration — which raises *confidence*, never *intent*.

### Negative evidence cannot be buried

Penalties are separate, signed line items on the score card: hiring freeze,
recently expanded TA team, contradictory sources, unverified postings, a
company outside its segment's size band. No quantity of weak positives can
outvote them, and conflicting evidence routes the lead to **review** rather
than to Teams or to the silent "below threshold" pile.

### Every signal expires

Each registry entry carries a TTL. An 18-month-old funding round is context,
not intent — it is dropped and recorded as expired. First-party activity decays
fastest (45 days); business triggers last 180.

---

## Two-stage AI validation

**Stage 1 — research.** Collects and classifies facts. It cannot reach a
conclusion without URLs and dates: `check_research_output()` enforces that
mechanically rather than trusting the prompt.

**Stage 2 — validation.** Tries to *disprove* the recommendation. The eight
questions from the brief run as deterministic checks against the same data the
scorer used, so the engine works with no model attached; `LLMClient` bolts a
model on top, never instead:

1. Is every cited job still active? 2. Are any duplicates? 3. Did the person
leave? 4. Is the "new role" advisory? 5. Is the trigger old? 6. Do they already
have enough recruiters? 7. Is there a better buyer? 8. Are several signals
really one event?

A `fail` rejects. A `review` sends it to a human. Only leads that survive both
passes are ranked.

---

## Accounts before people

One qualified account produces **one** primary buyer plus up to two secondary
stakeholders — never five separate "top leads" from the same company. Priority
comes from the segment (`buyer_priority`), and:

* employment is re-verified within 7 days of delivery, or the lead is not
  deliverable;
* people with no purchasing influence are excluded;
* procurement is a stakeholder, never the opening contact;
* duplicate seats do not fill the committee.

---

## No quota

`max_leads: 50`, `min_leads: 0`. If nine accounts pass this week, leadership
gets nine. If none do, the channel gets one honest card saying so. Scarcity is
evidence the threshold is working, and the engine never manufactures a lead to
fill a slot.

Suppression runs *before* the cap, so a repeat never costs a fresh lead its
place in the queue.

---

## Delivery

Cards go out through the Teams Workflows app (Power Automate → "When a Teams
webhook request is received"), which accepts the standard message-attachment
envelope:

```bash
python3 -m taasflow_intent run \
    --accounts accounts.json \
    --webhook "$TEAMS_WEBHOOK_URL" --deliver
```

Each card carries the headline, the three scores side by side, *why now*, the
likely problem, the TaaSFlow angle, evidence links, what could **not** be
confirmed, the recommended action, and six controls:

`Approve · Reject · Wrong timing · Wrong company · Wrong buyer · Already known`

While `manual_review_all` is on (the first four to six weeks), every card is
flagged for supervised review.

---

## The feedback loop

Card clicks and CRM outcomes are the training data. Delivery records keep each
lead's intent factor points, so an outcome can be attributed to the factors
that actually produced it:

```bash
python3 -m taasflow_intent feedback --domain acme.io --outcome meeting_booked
python3 -m taasflow_intent metrics --by-segment
python3 -m taasflow_intent recalibrate --write config.json
```

| Metric | Initial goal |
| --- | --- |
| Leadership acceptance rate | 70%+ |
| Evidence accuracy | 95%+ |
| Correct decision-maker rate | 85%+ |
| Duplicate / stale lead rate | under 3% |
| Positive reply rate | by segment |
| Meeting rate | by signal combination |
| Lead-to-opportunity rate | the model's objective |

Recalibration optimises for **meetings and opportunities**, not LinkedIn
acceptance rates, and is deliberately conservative: it needs ~100 scored
outcomes, needs both successes and failures, moves no factor more than 25% in
one pass, and renormalises so the score still means "out of 100".

---

## The MVP: the engagement lane

Where the brand is strong, the highest-yield signal is not something you go and
find — it is people already interacting with you. The MVP runs on that alone,
**costs no Apollo credits**, and takes about ten minutes a week to feed.

```bash
python3 -m taasflow_intent engage \
    --engagement data/engagement.csv --deliver
```

```
TaaSFlow Buyer Intent Queue — engagement lane — 2026-08-05
6 engagements from 5 people across 4 companies
4 accounts evaluated · 2 delivered · 0 to review · 1 below threshold · 1 rejected

  Tier B  acme.io    fit 60 / intent 78 / confidence 86  → Jane Smith (VP Talent Acquisition)
      → reply in the thread they started
  Tier B  globex.com fit 58 / intent 77 / confidence 86  → Marta Kowalski (Head of Global TA)
      → reply in the thread they started
```

And the card leads with the only thing that matters on a warm lead:

> **They came to you** — Commented on TaaSFlow hiring content describing their own pain · 2d ago
>
> > This is us. We can't find senior backend engineers and the roles have been open for months — how do you handle that?
>
> [Open the thread](#)

### Why this is first-party, not a loosened rule

Engagement with **TaaSFlow's own** LinkedIn presence — your post, your page,
your profile, your DMs — is a first-party signal by the same logic as a visit to
your own website: it happened on property you control and you watched it happen.
`SourceKind.LINKEDIN_OWNED` is authoritative for the first-party claim, while
plain `LINKEDIN` (a stranger's post) is not. So the hiring-evidence rule did not
have to be weakened to make LinkedIn central; the taxonomy just had to stop
mislabelling your own audience as third-party inference.

### Two lanes, because they ask different questions

| | Outbound | Engagement |
| --- | --- | --- |
| How we found them | we went looking | they came to us |
| Burden of proof | hiring evidence | the engagement itself |
| No verified roles | **rejected** | a note on the card |
| Primary contact | most senior relevant seat | **the person who engaged** |
| Fit / Intent / Confidence | 80 / 65 / 80 | 55 / **70** / 75 |

Intent is held *higher* in the engagement lane, not lower — the evidence is
direct rather than inferred, so a lead has less excuse for scoring badly. Fit is
lower because with no Apollo pull "fit" mostly measures how much we know about
the company; the hard exclusions (geography, size band, agency, customer,
do-not-contact) do the real qualifying, and the rest is qualified in the reply.

The engaged person becomes the primary contact even when a more senior title
sits on the account. Ignoring the commenter to cold-open their CHRO is how a
warm thread gets wasted; the senior seat becomes the secondary stakeholder.

### Absent evidence is not negative evidence

The lane surfaced a flaw worth stating plainly: scoring "we haven't pulled their
job postings" the same as "they have no open roles" punishes an account for
research we chose not to spend credits on. `HiringProfile.measured` separates
the two. When no pull has happened, the hiring factors leave the *denominator*
rather than scoring zero, and the card says `hiring evidence is absent, not
negative`. A measured zero still counts against the account — that one is
evidence.

### What it still refuses to do

* An engagement with no captured title is not deliverable — no live profile was
  observed, so employment is unverified.
* An engagement older than 14 days goes to review: a reply that late reads as
  cold outreach.
* A lone reaction from a junior title does not qualify. In the shipped sample,
  two of four engaged companies are held back.
* Do-not-contact, existing customers, unsupported geographies and out-of-band
  company sizes still reject in both lanes.

### Derived patterns

Two things the log gives you that scanning notifications does not:

* **`repeat_brand_engagement`** — the same person interacting more than once.
  The pattern is the signal.
* **`colleague_also_engaged`** — two people from one company engaging. That is a
  buying committee forming, not two coincidences.

### Feeding it

One CSV, maintainable by hand from LinkedIn notifications:

```csv
person_linkedin_url,person_name,person_title,company,domain,engagement_type,observed_on,url,content_title,text
https://linkedin.com/in/jane,Jane Smith,VP Talent Acquisition,Acme,acme.io,comment,2026-08-03,https://linkedin.com/posts/taasflow-1,Why shortlists fail,"This is us — we can't find senior backend engineers"
```

`engagement_type` is one of `message`, `dm_reply`, `comment`, `share`,
`connection_accepted`, `profile_view`, `reaction`, `follow`. A comment's text is
scanned for the commenter describing *their own* pain, which scores materially
higher than a supportive one — and the quote always travels with the signal.

Add `--leads sales_nav.csv` for connection degree and mutual connections, and
`--snapshots data/job_snapshots.json` to attach hiring evidence for any account
`sync` has already pulled. Neither is required.

---

## Running on Apollo + LinkedIn only

The stack is two tools, so each one does the job it is actually good at:

| Layer | Tool | Feeds |
| --- | --- | --- |
| Company universe + job counts | Apollo company search | `company`, the cheap gate |
| Verified hiring activity | Apollo job postings + snapshots | `openings` |
| Identity verification | Apollo people | `employment_verified_at` |
| Buying committee + reachability | Sales Navigator export | `people`, `linkedin` |
| Buyer intent | LinkedIn activity log | Tier 4 signals |
| Company events | LinkedIn company page | Tier 3 signals |
| Suppression + history | `store.py` | delivery history |
| Delivery | Power Automate + Teams | Adaptive Cards |

```bash
python3 -m taasflow_intent sync --segment series_a_c \
    --leads exports/sales_nav_leads.csv \
    --activity exports/linkedin_activity.json \
    --max-credits 25 --out data/accounts.json

python3 -m taasflow_intent --profile linkedin_first run \
    --accounts data/accounts.json --deliver
```

### Credit economics decide the architecture

Apollo prices the two endpoints very differently:

* **company search** — 1 credit per request, up to 100 companies *with* their
  active job counts, job titles, locations and headcount growth;
* **job postings** — 1 credit per company, the only per-role view.

Monitoring 1,000 accounts by pulling postings for each is 1,000 credits a week.
So the sync is two-staged, and the first stage is free per-account:

```
stage 1   company search (1 credit / ~100 companies) → prequalify on job count
stage 2   job postings   (1 credit / company)        → survivors only, busiest first
```

`CreditBudget` is a hard ceiling. When it runs out, the accounts it could not
reach are listed as **not enriched** — never silently dropped, because a
truncated sync and a quiet market look identical in a summary line.

### Snapshots replace the careers-page check

The original rule was "an opening is active only when its application page still
works". With no crawler, that rule is re-expressed against what Apollo gives us
— the set of roles live *now* — plus the history Apollo cannot provide.
`snapshots.py` stores every pull and diffs them:

* **active** — present in the latest pull *and* seen in at least two, so a feed
  artefact cannot become evidence;
* **closed** — present before, absent now. It stops counting immediately;
* **reposted** — gone, then back. That is a signal, and it is now measured;
* **a real baseline** — what was open 30 days ago, counted then. The fallback
  reconstruction can only see roles still live today, so it undercounts a
  company that *filled* six roles last month — precisely the company worth
  calling.

The first pull therefore confirms nothing. A brand-new account is *unverified*,
not empty, and the card says so.

### What LinkedIn is and is not allowed to prove

Authority is per claim, not per source (`ClaimKind` in `models.py`). LinkedIn is
the best source for what a person's title is and what they posted on Tuesday,
and one of the worst for whether a requisition is open. A flat authority list
either throws the LinkedIn signal away or lets it certify hiring it cannot see.

| Claim | Authoritative sources |
| --- | --- |
| Hiring | Apollo jobs, careers page, structured provider, first-party, CRM |
| Identity | Apollo, LinkedIn, Sales Navigator, company site, CRM |
| Person activity | LinkedIn, Sales Navigator, first-party, CRM |
| Company event | Company site, news, LinkedIn company page, CRM |

So a Tier 2 hiring signal sourced only from LinkedIn is discarded, while a Tier
4 post is fully scored. Post classification is keyword-based and always carries
the quote and link it fired on; anything ambiguous is recorded as unclassified
rather than guessed at.

### The `linkedin_first` profile

`--profile linkedin_first` reweights intent for a stack with no website pixel
and LinkedIn as the channel:

| Factor | Default | `linkedin_first` | `linkedin_only` (MVP) |
| --- | --- | --- | --- |
| First-party / brand engagement | 25 | 10 | **45** |
| Verified openings | 20 | 20 | 15 |
| Hiring acceleration | 15 | 12 | 4 |
| Aged / repeated roles | 15 | 12 | 7 |
| Capacity gap | 10 | 8 | 2 |
| Company trigger | 10 | 10 | 4 |
| Buyer activity | 5 | **18** | 8 |
| Buyer reachability | — | **10** | **15** |

Reachability is new and it earns its place: on a LinkedIn-only channel, a
verified hiring problem you cannot open a conversation about is a research note,
not a lead. It scores connection degree, mutual connections, recency of activity
and whether there is a post worth replying to — and the card tells you the
opening move.

Hiring evidence still outweighs person signals 44 to 28. A loud buyer at a
company with no verified roles does not qualify, and there is a test that says
so.

---

## Pilot plan

Sized to the credit budget rather than to an ambition:

1. **Week 1.** Pick one segment. Sweep 1–2 search pages (1–2 credits) to build a
   candidate list, and set `--max-credits` to what you can afford weekly. At 25
   credits you enrich ~23 accounts per cycle — choose the gate (`--min-jobs`)
   so those are the right 23.
2. **Weeks 1–2.** Two pulls before anything is confirmed. Expect the first cycle
   to deliver nothing; that is the snapshot rule working, not a failure.
3. **Weeks 3–6.** Keep `manual_review_all: true`. Record every outcome,
   including the negative ones — `wrong_buyer` and `false_hiring_signal` are the
   most informative things leadership can click.
4. **After ~100 reviewed recommendations.** Run `recalibrate`, inspect the
   proposed weights, write them deliberately. Check `metrics --by-segment`
   against the goal table before widening automation.

If the credit budget is the binding constraint — and at 11 remaining credits it
is — the highest-leverage upgrade is Apollo credits, not more signals. Every
other part of the engine is already cheap.

---

## Running it

Standard library only — Python 3.11+, no dependencies.

```bash
python3 scripts/generate_sample_accounts.py     # regenerate the fixture
python3 -m unittest discover -s tests -t .      # 208 tests
python3 -m taasflow_intent --as-of 2026-08-05 card \
    --accounts data/sample_accounts.json --domain acme.io   # inspect a card
```
