# Bot 16 · New Client Setup

**Purpose** — signed → fully scaffolded in 5 minutes: folders, RAID onboarding
rows, Attio record, Teams channel, access-request email.
**Trigger** — Microsoft Forms "New Client Intake" submitted, or an instant button
with the same inputs.
**Model** — none. Pure PA.
**Wave** — 4, but genuinely independent: build it when the next client signs, not
before. Its value is entirely in not doing this by hand at 6pm on a Friday.

---

## The form

Microsoft Forms, "New Client Intake":

| Field | Type | Notes |
|---|---|---|
| Client name | Text, required | Becomes the `Clients.Title` — the exact string every other bot matches on |
| Primary domain | Text, required | No `https://`, no `www.` — say so in the field description |
| Additional domains | Text | Comma-separated |
| Main contact name | Text, required | |
| Main contact email | Text, required | |
| Account owner | Choice, required | Your team list |
| Services | Choice, multi | Include a `local / GBP` option — it drives the conditional onboarding tasks |
| Start date | Date, required | |

Trigger: **Forms — When a new response is submitted** → **Get response details**.

> Normalise the client name once, immediately: `trim()` it. A trailing space in
> `Clients.Title` breaks every `eq` filter in Books 1–3 and produces no error
> anywhere — the flows just quietly find nothing.

---

## TRY scope

### 1. Guard against duplicates

**SharePoint — Get items** `Clients`, `Title eq '<name>'`. If found, DM the
submitter "Client already exists — nothing created" and Terminate Succeeded.

Re-running this flow for an existing client creates eight folders, twelve
workplan rows and a second Teams channel. The guard is four actions and it is the
most valuable part of the flow.

### 2. SharePoint folders ×8

**SharePoint — Create new folder**, once for the client root and once per
subfolder:

```
Clients/{name}/
Clients/{name}/Strategy
Clients/{name}/Campaigns
Clients/{name}/Reports
Clients/{name}/Creative
Clients/{name}/Meetings
Clients/{name}/SOP
Clients/{name}/Assets
```

Put them in an **Apply to each** over a hard-coded array of the seven subfolder
names — one action instead of eight, and adding a folder later is a one-word edit.

Also create `Reports/{name}` in the **Reports** library — that is where Bot 12
writes, and its "create folder if missing" step is wrapped in a
continue-on-failure scope precisely because this flow should have made it already.

### 3. Onboarding tasks → tblWorkplan

**SharePoint — Get items** `OnboardingTasks`, Order By `SortOrder asc`.

**Filter array** — keep rows where `AppliesIf` is empty **or** the form's Services
contains it:
```
@{or(empty(item()?['AppliesIf']), contains(toLower(outputs('services')), toLower(item()?['AppliesIf'])))}
```
That is what makes "GBP audit" and "canonical NAP confirmed" appear only for
local clients.

**Apply to each** — concurrency 1 → **Excel — Add a row**, `tblWorkplan`:

| Column | Value |
|---|---|
| Client | the client name |
| Item | `@{item()?['Title']}` |
| Owner | form's account owner if `DefaultOwner` is `account-owner`, else the named role's person from AgentState `role-owners` |
| Due | `@{addDays(outputs('startDate'), item()?['DueOffsetDays'], 'yyyy-MM-dd')}` |
| Priority | `normal` |
| Status | `open` |
| AddedBy | `new-client-setup` |
| AddedAt | now |

### 4. Attio records

**HTTP POST** `https://api.attio.com/v2/objects/companies/records` — company,
with the domain attribute set. Parse the returned `record_id`.
**HTTP POST** `.../objects/people/records` — the main contact, linked to the
company record.

Attio's assert/upsert endpoint (`PUT .../records?matching_attribute=domains`) is
safer than POST here — it will not create a duplicate company if the domain is
already in the workspace, which happens often when the prospect was in the CRM
before they signed.

### 5. Teams channel

**Teams — Create a channel** in the clients team, name = client name.
Parse the returned channel id — **you need it in step 7 and there is no easy way
to get it later**.

**Teams — Post message in a chat or channel** → the new channel: the kickoff
checklist (the onboarding task list rendered as a bulleted message, so the
channel opens with context instead of silence).

### 6. Access-request email — the Highlander lesson as a form letter

**Outlook HTTP** — `POST /v1.0/me/messages` with `isDraft: true`, to the main
contact, cc the account owner:

> To get started we need access to the accounts below. Each line has the exact
> path — most take under a minute.
>
> - **Google Business Profile** — Business Profile → Menu → Business Profile
>   settings → People and access → Add → invite marketing@taasflow.com as Manager
> - **Google Ads** — Ads → Admin → Access and security → + → invite
>   ads@taasflow.com as Admin
> - **Local Services Ads** — LSA dashboard → Settings → Account access → Add user
>   → ads@taasflow.com as Admin. If the account sits under a personal Gmail,
>   please also move billing and ownership to a company address.
> - **Google Analytics 4** — Analytics → Admin → Property access management → +
>   → analytics@taasflow.com as Editor
> - **Google Search Console** — Settings → Users and permissions → Add user →
>   analytics@taasflow.com as Full
> - **Google Tag Manager** — Admin → User Management → + → analytics@taasflow.com
>   as Publish
> - **Meta Business** — Business Settings → Users → People → Invite →
>   marketing@taasflow.com, assign the Page and Ad Account with Full control
> - **Website CMS / hosting** — Admin → Users → Add user →
>   marketing@taasflow.com as Administrator
> - **DNS / registrar** — delegate access, or send a temporary read-only login
> - **Canonical NAP** — reply with the exact business name, address and phone as
>   they should appear everywhere. One authoritative version, in writing.
>
> If any of these sit with someone else on your side, tell me who and I'll ask
> them directly.

Keep this text **in the `Rubrics` library** as `access-request-template.txt` and
read it with "Get file content using path", rather than pasting it into the flow.
Then it is the same file Bot 17 uses, edited in one place. The LSA note exists
because of a real incident; do not let it drift out of one copy.

### 7. Register the client everywhere

**SharePoint — Create item** `Clients`:
Title, Domains, MainContact, ContactEmail, Owner, OwnerEmail, TeamsChannelId
(step 5), TeamsGroupId, AttioRecordId (step 4), Reports `weekly`, Services,
StartDate, Status `active`.

**SharePoint — Create item** `Domains`, one per domain: Client, MonitorDNS `true`.
This is what starts Bot 6's DNS monitoring on day one rather than after the first
outage.

**SharePoint — Create item** `ClientAccess` — one row per asset in AgentState
`access-standard-assets`, Status `pending`, Owner = account owner. Add
`Local Services Ads` when Services contains local.

That seeding is what makes Bot 17 work. A client not seeded here is a client Bot
17 will never chase, and nobody will notice for a month.

### 8. AgentLog + confirm

DM the account owner: "{client} scaffolded — channel, folders, {n} onboarding
tasks, access email drafted (review & send)."

---

## CATCH / FINALLY

Per `shared/02-try-catch.md`. This flow is **not** idempotent past step 1, so the
Catch message must say **which step failed** — a failure at step 5 leaves folders
and tasks created but no channel, and the fix is manual. Include
`first(body('Filter_failed_actions'))?['name']` prominently.

Consider a `setup-progress:{client}` AgentState key updated after each major
step, so a re-run can be resumed by hand rather than restarted.

---

## Test plan

1. Run against a fake client (`ZZ Test Co`). Walk the whole tree: folders,
   channel, twelve workplan rows, Attio records, three SharePoint list rows,
   one draft email.
2. Run it **again** with the same name. Confirm the duplicate guard stops it
   cold.
3. Run with Services including `local`. Confirm the GBP audit and NAP tasks
   appear and the LSA access row is created.
4. Delete everything the test created — including the Attio records, which the
   duplicate guard will not catch on a re-test.

## Known failure modes

| Symptom | Cause |
|---|---|
| Every downstream bot ignores the new client | Trailing space in `Clients.Title` |
| Bot 17 never chases the new client | `ClientAccess` rows not seeded (step 7) |
| Bot 7 posts recaps nowhere | `TeamsChannelId` not captured in step 5 |
| Duplicate Attio company | POST used instead of the domain-matched assert |
| Second run creates a parallel universe | Duplicate guard missing |
| Onboarding due dates all today | `DueOffsetDays` added to `utcNow()` instead of the form's start date |
