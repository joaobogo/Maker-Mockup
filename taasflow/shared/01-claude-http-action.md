# The reusable Claude HTTP action

Every "Claude call" in Books 1–3 is this one action, with two things swapped:
the rubric filename and the user content. Build it once, copy-paste it forever.

## Connector

**HTTP** (premium). Not the "Anthropic" connector — the raw HTTP action keeps the
request body under your control, which is what makes the rubric-in-SharePoint
pattern work.

## Action config

| Field | Value |
|---|---|
| Method | `POST` |
| URI | `https://api.anthropic.com/v1/messages` |
| Headers | `content-type: application/json`<br>`anthropic-version: 2023-06-01`<br>`x-api-key: @{body('Get_secret')?['value']}` |

> **Never paste the key into the action.** Use Azure Key Vault ("Get secret",
> secret name `anthropic-api-key`) or an environment variable in the solution.
> A key inline in a flow definition travels with every export of that solution.

## Body

```json
{
  "model": "claude-sonnet-5",
  "max_tokens": 2000,
  "temperature": 0,
  "system": "@{body('Get_rubric_file_content')}",
  "messages": [
    {
      "role": "user",
      "content": "@{variables('payload')}"
    }
  ]
}
```

- `system` — the rubric. Comes from **SharePoint → Get file content using path**,
  path `/Rubrics/<name>.txt`. Editing behaviour is then editing a text file, with
  no flow edit, no republish, no version bump.
- `content` — `variables('payload')`, a string variable you build immediately
  before the call with `json(...)` or a Compose. Always send the input as a JSON
  string that matches the INPUT block in the rubric.

### Models per bot

| Model | Bots | Why |
|---|---|---|
| `claude-haiku-4-5-20251001` | 9 | Per-email volume. Cheap model, narrow task. |
| `claude-sonnet-5` | 7, 8, 10, 12, 14, 15, 17 | Default. Judgement + drafting. |
| `claude-opus-5` | 11, 13 | Synthesis across many sources, low volume, high stakes. |

`max_tokens` per bot is in each rubric header. Do not raise it to "be safe" —
a truncated response is a loud failure, an oversized one is a silent cost.

`temperature` is `0` everywhere. These are extraction and classification jobs.

## Reading the response — two Parse JSON actions

The API returns an envelope; the model's own JSON is a *string inside* it.

1. **Parse JSON** — content `@{body('HTTP_Claude')}`, schema
   `schemas/_claude-response.json`.
2. **Parse JSON** — content
   `@{body('Parse_Claude_envelope')?['content'][0]?['text']}`, schema
   `schemas/bot<NN>-<name>.json`.

For prose-output bots (11, 12, 13) skip step 2 — the text at
`content[0].text` *is* the deliverable.

### Guard against fenced output

If a model ever wraps its JSON in ```` ```json ````, step 2 fails. Cheap
insurance — put this Compose between the two Parse actions and parse *its*
output instead:

```
@{trim(replace(replace(body('Parse_Claude_envelope')?['content'][0]?['text'], '```json', ''), '```', ''))}
```

## Cost logging

Immediately after the call, write `usage.input_tokens` and `usage.output_tokens`
to the AgentLog row. Bot 9 runs per email — without this you will not notice a
cost regression until the invoice.

## Retry

The HTTP action's built-in retry policy: **exponential, 4 retries, 5s interval**.
Anthropic 429s and 529s are transient; the default PA retry handles them. A 400
is your payload and will never succeed on retry — that is what the Catch scope
is for.
