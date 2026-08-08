# Bot 18 — GBP Operator (content factory) · BUILD

**Class:** `HYBRID`. Stated plainly: there is no GBP connector, the official API needs Google
approval, and profile editing is browser work. **PA owns the content factory and the calendar.
Execution is a Dispatch session through Chrome, or a human pasting.** This flow does not pretend
otherwise, and neither should the Teams message it posts.

## Before you start

- `Bot18_Enabled` set on the local clients you want.
- `GBP-Queue/{slug}/pending/` and `posted/` folders exist.
- **Bot 1 (RAID Updater) is live.** Without completed-work rows, every post is generic — which is
  precisely the failure the rubric exists to prevent. Building 18 before 1 produces a bot that
  reliably generates content nobody wants to publish.
- Rubric: `rubrics/gbp-posts.txt` → `rubric_gbp_posts`.

## Build

1. Recurrence, Mondays 09:00.
2. Get `Clients` where `Active`, `Bot18_Enabled`, `ClientType eq 'local'`.
3. Apply to each, concurrency 1.
4. Pull the last 7 days of `Done` RAID rows for the client — the source material.
5. Read `AgentState` `gbp-archive-{slug}` → the last 12 angles.
6. One Sonnet call at temperature 0.7 with the rubric.
7. **Deterministic de-dup gate:** if the returned `angle` appears in the last 6 archived angles,
   do not queue — write an `AgentLog` warn row instead. A de-dup rule enforced only by the thing
   being de-duped is not enforced.
8. Otherwise: write `pending/{date}.html`, append the angle to the archive (keep 12).
9. After the loop: one Teams post naming the clients whose queue is ready.

## The human half

You message Dispatch **"run the GBP queue"**. Claude opens the profiles through your Chrome —
the Aug 7 Highlander session is the reference: categories, posts, Q&A, services — then moves each
file to `posted/`.

Monthly: rerun the full audit playbook per client and file the report to the client folder.

**The `pending/` → `posted/` move is the completion signal**, and it is what feeds next week's
de-dup. If nobody moves files, the archive stops growing and angle-repetition creeps back in.
Bot 10 (Chaser) sees stale `pending/` files and nags — let it.

## Test it

1. Run manually for one client with real RAID rows. Read the post. Ask honestly: could this be
   pasted onto any other contractor's profile in any other town? If yes, the rubric did not load.
2. Run again immediately. The second run should hit the de-dup gate and log a warn rather than
   queueing a near-duplicate.
3. Run for a client with **no** completed work. Expect `flag_thin_week: true` and a visible red
   marker in the queued file — the bot telling you it is running on fumes is the feature.

## Gotchas

- **Don't let it post.** Nothing in this flow touches a live profile, and it should stay that way
  until the API path below is real.
- `flag_thin_week` firing every week is a signal about the *client relationship*, not the bot.
  It means no logged work — either the work is not being captured, or there is no work.
- The archive keeps 12 angles but de-dups against the last 6. That gap is deliberate: an angle
  can come back around after a quarter and still feel fresh.
- Temperature 0.7 here, unlike everything else in this kit. Content wants variance; classification
  does not.

## Upgrade path to fully green

If client count justifies it, apply for **Google Business Profile API** access — free, roughly
1–2 weeks. Then `Publish_to_GBP` becomes one HTTP action in this flow, the queue folder becomes
an audit trail rather than a to-do list, and this bot turns green. Nothing else in the definition
changes, which is why the content factory is built as a separate concern from the posting.
