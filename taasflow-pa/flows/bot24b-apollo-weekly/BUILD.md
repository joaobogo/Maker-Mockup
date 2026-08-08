# Bot 24b — Apollo weekly sequence stats · BUILD

**Class:** `PA_PLUS_KEY` · Separate flow from 24a. Fridays 16:00.

## Build

1. Recurrence, Fridays 16:00.
2. HTTP → Apollo `emailer_campaigns/search`.
3. **Inline code** builds the deterministic table: per-sequence sent / delivered / opens /
   replies / positives / unsubs / bounces, plus derived rates and the account average.
4. Condition on `judgeable_count > 0`.
5. One Sonnet call with `rubric_apollo_weekly` → post to `#growth`.
6. If nothing is judgeable, post that plainly instead.

## The volume gate is code, not prompt

`judgeable: sent >= 50` is computed in step 3, before the model sees anything. The rubric says the
same thing in words, but a rule that exists only in a prompt is a rule the model can be talked out
of by an interesting-looking dataset. Two enforcement points, one of which is arithmetic.

A week where the honest answer is "not enough happened to say anything" is a legitimate output.
The `else` branch exists so that answer gets posted rather than quietly skipped — silence reads
as "nothing to report", which is a different claim.

## Reading order for the metrics

1. **Positive rate** — a 12% reply rate that is all objections is losing.
2. **Reply rate** — the honest engagement signal.
3. **Open rate** — supporting evidence only. Image-proxy prefetch makes it unreliable, and it
   must never be the sole basis of a copy recommendation.
4. **Unsub rate above 2%** — headline regardless of everything else.
5. **Bounce rate above 5%** — a *list* problem. The flow flags it separately and says so, because
   the reflex is to rewrite copy that was fine.

## Gotchas

- Apollo's field names for campaign stats vary by plan and API version. The Inline Code uses
  `coalesce`-style fallbacks; verify the first run's table against the Apollo UI before anyone
  makes a decision from it.
- Step-level breakdown needs a second call per sequence (`emailer_steps`). Add it only if the
  channel actually reads the summary — the rubric's most useful output ("step 3 is where this
  sequence loses people") depends on it, but an unread report is not worth the calls.
- This flow never writes to Apollo. It points at a step; a human writes the copy.
