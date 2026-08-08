# Environment variables & connections

Create these **before** importing any flow — every `definition.json` in `flows/` references them
by these exact names. In a solution, they are Environment Variables; outside a solution, they are
Compose actions at the top of each flow (the `BUILD.md` files note both paths).

Secrets go in Azure Key Vault where you have it, and in a Secret-type environment variable where
you don't. No key is ever pasted into a flow action's body in this kit — the definitions all use
`@parameters('...')` or the `environmentVariables` lookup.

## Configuration (non-secret)

| Name | Example | Used by |
|---|---|---|
| `taasflow_SiteUrl` | `https://contoso.sharepoint.com/sites/TaaSFlow` | all |
| `taasflow_MetricsWorkbookPath` | `/AgentFiles/Metrics.xlsx` | 19, 20, 21 |
| `taasflow_TeamId` | Teams group id | 18–25 |
| `taasflow_Channel_Marketing` | channel id | 18, 20 |
| `taasflow_Channel_Leads` | channel id | 23, 24 |
| `taasflow_Channel_Growth` | channel id | 24 |
| `taasflow_Channel_Ask` | channel id | 25 |
| `taasflow_EscalationUser` | `john@…` | 23 |
| `taasflow_AdsOwner` | `ads-owner@…` | 21 |
| `taasflow_QuietHours` | `21:00-07:00` | all scheduled |
| `taasflow_Timezone` | `America/New_York` | all scheduled |
| `taasflow_ClaudeModel_Fast` | `claude-haiku-4-5-20251001` | 21, 23, 24a |
| `taasflow_ClaudeModel_Judgment` | `claude-sonnet-5` | 18, 19, 20, 24b, 25 |
| `taasflow_Bot23WebhookUrl` | generated on first save of Bot 23 | 24 |
| `taasflow_Bot21WebhookUrl` | generated on first save of Bot 21 | Ads Scripts |

> The two webhook URLs are chicken-and-egg: import Bot 23 and Bot 21 first, copy the URL that
> the HTTP trigger generates, then fill these in. That is why the deploy order in the README
> starts with 23.

## Secrets

| Name | Where to get it | Cost | Used by |
|---|---|---|---|
| `taasflow_ClaudeApiKey` | console.anthropic.com | usage | 18–25 |
| `taasflow_DataForSeoLogin` | dataforseo.com | ~$0.002/lookup | 19, 20 |
| `taasflow_DataForSeoPassword` | dataforseo.com | — | 19, 20 |
| `taasflow_Bot21Secret` | invent one, put the same value in the Ads Script | free | 21 |
| `taasflow_ApolloApiKey` | Apollo → Settings → Integrations → API | included in plan | 24 |
| `taasflow_AttioApiKey` | Attio → Workspace settings → API | included | 23, 24 |
| `taasflow_NotionApiKey` | notion.so/my-integrations | free | 25 |

DataForSEO authenticates with HTTP Basic: the definitions build
`Basic @{base64(concat(login,':',password))}` inline rather than storing a pre-encoded header, so
rotating the password is a one-field change.

## Connections (connection references)

| Connector | Licence | Notes |
|---|---|---|
| SharePoint | Standard | |
| Office 365 Outlook | Standard | Bot 23 trigger, Bot 4 drafts |
| Microsoft Teams | Standard | |
| Excel Online (Business) | Standard | `Metrics.xlsx` must live in SharePoint/OneDrive, not on a local path |
| Microsoft Forms | Standard | Bot 21 LSA path, Bot 23 |
| **HTTP** | **Premium** | Claude, DataForSEO, Apollo, Attio, Notion |
| **HTTP with Microsoft Entra ID** | **Premium** | Bot 25's Graph `/search/query`, Bot 23's reaction check |

Premium is the whole reason the fleet costs ~US$15/mo: one Power Automate Premium seat on the
service account covers every HTTP action across all 25 bots.

## Graph permissions (Bot 25, Bot 23)

The *HTTP with Microsoft Entra ID* connector runs delegated as the signed-in service account, so
no app registration and no admin consent are required for:

- `POST /v1.0/search/query` — `Files.Read.All`, `Sites.Read.All`, `Chat.Read` (delegated)
- `GET /v1.0/teams/{id}/channels/{id}/messages/{id}` — reactions, for Bot 23's claim check

The optional permissions sweep in Bot 25 (`GET /drives/{id}/items/{id}/permissions`) works
delegated too, but only over items the service account can see. Give it read access to the client
folders and nothing else — a sweep that reports "nothing shared externally" because it could not
see the files is worse than no sweep.

## Rate limits worth knowing before you build

| API | Limit | How this kit stays under it |
|---|---|---|
| Anthropic | tier-dependent RPM | One call per client per run, never per item; Bot 19 batches all new reviews into one call |
| DataForSEO | 2,000 calls/min, 30 concurrent | Bot 20 runs its keyword loop sequentially (see below); Bot 19 caps client concurrency at 3 |
| Apollo | 200/min | Bot 24a hourly, one paged read |
| Graph search | 25 QPS | Bot 25 is user-triggered |
| PA (Premium) | 40,000 API calls/day | Whole fleet's steady state is ~2,000/day |
