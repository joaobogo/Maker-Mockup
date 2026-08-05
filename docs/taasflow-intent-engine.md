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
| `delivery/` | Adaptive Card + Power Automate webhook |
| `feedback.py` | Outcomes, quality metrics, weight recalibration |
| `store.py` | Delivery history and suppression |

### Hiring facts are verified, not asserted

* An opening counts as **active** only when its own application page still
  works (`ApplyStatus.OK`). Unchecked postings are recorded, never counted.
* Duplicates are consolidated by requisition id, then by title + location. The
  earliest sighting wins, so ageing is not reset by a re-crawl.
* Aggregator postings that the company's own site does not carry are dropped.
* Acceleration is derived from `first_seen` / `last_seen`: *what was open 30
  days ago* versus what is open now. With no baseline the change is `None`
  rather than an invented percentage.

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

## Where this sits in the stack

The engine does not fetch anything itself — ingestion stays at the edge, which
is what keeps the scoring testable and the orchestration layer replaceable.

| Layer | Tool | Feeds |
| --- | --- | --- |
| Company + buyer universe | Sales Navigator | `company`, `people` |
| Enrichment, monitoring, orchestration | Clay | the whole account record, weekly |
| Verified hiring activity | PredictLeads / Clay job data | `openings` (with `first_seen`, `last_seen`, `apply_status`) |
| Identity verification | Apollo, ZoomInfo | `employment_verified_at`, `linkedin_url` |
| Primary evidence | Company careers pages, news | `evidence[]` |
| First-party intent | Website tracking | Tier 1 signals |
| Suppression + history | CRM / `store.py` | `crm`, delivery history |
| Reasoning | `validation.py` + an LLM | research and validation passes |
| Delivery | Power Automate + Teams | Adaptive Cards |

Input shape is documented in `taasflow_intent/loader.py`; see
`data/sample_accounts.json` for a worked example.

---

## Pilot plan

1. **Weeks 1–2.** Load 500–1,000 target accounts across the five segments.
   Monitor weekly. Keep `manual_review_all: true` and review every delivered
   lead by hand.
2. **Weeks 3–6.** Keep reviewing. Record every outcome, including the negative
   ones — `wrong_buyer` and `false_hiring_signal` are the most informative
   things leadership can click.
3. **After ~100 reviewed recommendations.** Run `recalibrate`, inspect the
   proposed weights, and write them to the config deliberately. Check
   `metrics --by-segment` against the goal table before widening automation.
4. **Then.** Relax `manual_review_all` only for segments whose evidence
   accuracy has actually held above 95%.

Expect 10–30 accounts delivered from 500–1,000 monitored. If the number is
much higher, the thresholds are too loose.

---

## Running it

Standard library only — Python 3.11+, no dependencies.

```bash
python3 scripts/generate_sample_accounts.py     # regenerate the fixture
python3 -m unittest discover -s tests -t .      # 129 tests
python3 -m taasflow_intent --as-of 2026-08-05 card \
    --accounts data/sample_accounts.json --domain acme.io   # inspect a card
```
