# The Try/Catch pattern

Every flow in the fleet has the same three top-level scopes. No exceptions —
a flow without a Catch fails silently at 3am and nobody knows for a week.

```
[Trigger]
├── Scope: TRY          (all real work)
├── Scope: CATCH        (runs after TRY — configure run after: has failed,
│                        is skipped, has timed out)
└── Scope: FINALLY      (runs after CATCH — configure run after: is successful,
                         has failed, is skipped)
```

## Configuring run-after

Right-click the scope → **Configure run after**.

- **CATCH**: tick `has failed`, `is skipped`, `has timed out`. Untick `is successful`.
- **FINALLY**: tick all four.

## CATCH contents

1. **Filter array** — to find what actually broke.
   - From: `@{result('TRY')}`
   - Condition: `@{item()['status']}` is equal to `Failed`
2. **Compose `errorSummary`**:
   ```
   @{first(body('Filter_failed_actions'))?['name']}: @{first(body('Filter_failed_actions'))?['error']?['message']}
   ```
3. **Teams — Post message in a chat or channel** → the `#bot-alerts` channel:
   ```
   ⚠️ <BOT NAME> failed
   Run: @{workflow()['run']['name']}
   Action: @{first(body('Filter_failed_actions'))?['name']}
   Error: @{first(body('Filter_failed_actions'))?['error']?['message']}
   Open: https://make.powerautomate.com/environments/@{workflow()['tags']['environmentName']}/flows/@{workflow()['name']}/runs/@{workflow()['run']['name']}
   ```
4. **Terminate** — status `Failed`. This is what makes the run show red in the
   run history instead of green-with-a-catch, which is the whole point.

> **Cursor rule:** the cursor advance lives at the END of TRY, never in FINALLY.
> If TRY failed, the cursor must not move — the next run re-reads the same window
> and the dedupe hash list prevents doubles. A cursor advanced in FINALLY turns
> one failed run into permanently skipped data.

## FINALLY contents

One **AgentLog** row, always, success or failure:

| Column | Expression |
|---|---|
| Title | `<bot-name>` |
| RunId | `@{workflow()['run']['name']}` |
| Status | `@{if(equals(result('TRY')[0]['status'],'Succeeded'),'ok','failed')}` |
| ItemsIn | items pulled this run |
| ItemsOut | rows written this run |
| TokensIn / TokensOut | from the Claude `usage` object, `0` if no call was made |
| Notes | `errorSummary`, or a one-line summary on success |
| RunAt | `@{convertFromUtc(utcNow(),'E. South America Standard Time','yyyy-MM-dd HH:mm')}` |

## Timezone

Every trigger and every timestamp uses **`E. South America Standard Time`**
(Brasília). Recurrence triggers: set the timezone on the trigger itself, do not
offset the hour by hand — that breaks twice a year.

For any expression producing a displayed or stored local timestamp:

```
convertFromUtc(utcNow(), 'E. South America Standard Time', 'yyyy-MM-dd HH:mm')
```

For comparisons and cursors, store **UTC ISO** (`utcNow()`) and convert only for
display. Mixing local time into a cursor is the single most common cause of
"it skipped a day".

## Concurrency

Set **Apply to each → Settings → Concurrency Control → 1** on every loop that
writes to Excel. The Excel connector is not safe under parallel row writes to the
same table; you get lost rows and no error.
