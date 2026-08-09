# Setting Flowie up

Everything here is portal clicking, DNS and secrets — the parts that cannot be
done from a repo. Roughly two hours end to end, most of it waiting for admin
consent and a TLS certificate.

Run `npm run doctor` after each section; it tells you what is still missing.

---

## 0 · Before you start

You need:

- An Entra (Azure AD) tenant where you can grant **admin consent** for
  application permissions. Without that, steps 1–2 stall.
- A domain you control for the bot endpoint (`flowie.taasflow.com` below).
- A VPS with a public IPv4 (2 GB is plenty).
- An Anthropic API key.
- An Attio API key.

---

## 1 · Entra app registration

Azure portal → **App registrations** → **New registration**.

- Name: `Flowie`
- Supported account types: *Accounts in this organizational directory only*
- Redirect URI: leave empty (the bot does not sign users in)

From the Overview page, note the **Application (client) ID** and **Directory
(tenant) ID**.

Then **Certificates & secrets** → **New client secret**. Copy the *Value*
immediately — it is shown once, and it is not the Secret ID.

```
MicrosoftAppId=<application (client) id>
MicrosoftAppPassword=<the secret VALUE>
MicrosoftAppType=SingleTenant
MicrosoftAppTenantId=<directory (tenant) id>
TENANT_ID=<directory (tenant) id>
```

One app registration does both jobs: the Bot Framework identity and Graph
access.

---

## 2 · Graph application permissions

Same app → **API permissions** → **Add a permission** → **Microsoft Graph** →
**Application permissions**:

| Permission | Why |
| --- | --- |
| `Chat.Read.All` | search chats |
| `ChannelMessage.Read.All` | search channel messages |
| `Mail.Read` | read the shared mailbox |
| `Mail.ReadWrite` | create drafts |
| `Calendars.Read` | meeting prep and the brief |
| `Files.ReadWrite.All` | the RAID workbook, filing documents |
| `Sites.Read.All` | SharePoint search |
| `User.Read.All` | resolve people to names |

**`Mail.Send` is deliberately absent.** Flowie drafts; a human releases. If you
grant it anyway, the code still will not send outside the approval path — but
do not grant it.

Click **Grant admin consent** and confirm every row shows a green tick.

---

## 3 · Azure Bot resource

Portal → **Create a resource** → **Azure Bot**.

- Bot handle: `flowie`
- Pricing tier: **F0** (free)
- Type of App: **Single Tenant**
- Creation type: **Use existing app registration** → paste the app ID, tenant
  ID and the client secret

Once created:

1. **Configuration** → Messaging endpoint:
   `https://flowie.taasflow.com/api/messages`
2. **Channels** → add **Microsoft Teams** → accept the terms.

The endpoint must already be serving HTTPS when Teams first calls it, so do
step 4 before testing.

---

## 4 · The VPS

Point `flowie.taasflow.com` at the box first — Caddy needs the DNS record to get
a certificate.

```bash
ssh root@your-box
git clone <your repo> /opt/flowie
DOMAIN=flowie.taasflow.com bash /opt/flowie/deploy/install.sh
```

The installer does: Node 22, Caddy (auto-HTTPS), a `flowie` system user,
`npm ci`, the systemd unit, ufw (22/80/443 only) and fail2ban. Read it before
running it — it is deliberately short.

Then fill in the secrets:

```bash
sudoedit /opt/flowie/.env         # .env.example lists every key with a comment
sudo -u flowie npm --prefix /opt/flowie run doctor
systemctl start flowie
journalctl -u flowie -f
```

`curl https://flowie.taasflow.com/api/messages` should return 401 — that is
botbuilder rejecting a request with no Bot Framework JWT, which is exactly what
you want to see.

---

## 5 · Finding the RAID workbook ids

Flowie addresses the workbook by drive + item id. With an access token:

```bash
# the site's default drive
GET /sites/{hostname}:/sites/{site-path}:/drive          → id  → RAID_DRIVE_ID

# then locate the workbook inside it
GET /drives/{RAID_DRIVE_ID}/root/children                → id  → RAID_ITEM_ID
```

The workbook must contain three **named tables** (Insert → Table, then rename in
the Table Design tab): `tblWorkplan`, `tblWeeklyRAID`, `tblCRM`. Column names
are read at runtime — `raid columns` tells you what Flowie sees. Add
`AddedBy`, `AddedAt`, `RequestedBy`, `UpdatedBy`, `UpdatedAt` columns if you want
the stamping (they are optional; Flowie only fills columns that exist).

`KNOWLEDGE_DRIVE_ID` is the drive holding the client folders referenced by
`sharepointFolder` in `config/clients.json`.

---

## 6 · The Teams app package

```bash
npm run icons            # only if you changed the icon script
npm run package:teams    # → teams/flowie-teams-app.zip
```

It substitutes the app id and `PUBLIC_HOST` from `.env` into the manifest.

Teams admin centre → **Teams apps** → **Manage apps** → **Upload new app**.
(For a first test, Teams client → **Apps** → **Manage your apps** → **Upload a
custom app** → *Upload for my org*.)

Then: search `Flowie` in Teams, DM it, and add it to the channels it should see.

---

## 7 · Wiring up the people

1. **Approvers.** Get each approver's Entra object id (Users → the person →
   Object ID) and put them in `APPROVERS`. Display names work too but are
   weaker — a guest can share a display name.
2. **`config/team.json`** — fill in each `aad` object id.
3. **`config/clients.json`** — replace the placeholder `teamsChannelId`s. Get
   one from Teams: channel → ⋯ → Get link to channel; the id is the
   `19:...@thread.tacv2` part.
4. **Conversation references.** Flowie can only speak first where it has been
   spoken to:
   - the owner DMs Flowie once → the morning brief has somewhere to land
   - post once in the alerts channel with `@Flowie hello` → the sentinel has
     somewhere to land, saved under `ALERTS_CHANNEL_KEY`

---

## 8 · The five-day plan

| Day | Milestone | Done when |
| --- | --- | --- |
| 1 | Echo bot live | `@Flowie` replies in a DM and in a channel through the VPS |
| 2 | Brain + read tools | `npm run smoke` passes all four checks; "What's open for Highlander?" is answered from the real RAID; mail and file search work |
| 3 | Writes + tiers | "Add X to the RAID, due Friday" lands a row and reports it; a draft is created; propose → 👍 → sent works end to end |
| 4 | Heartbeat | The brief and the sentinel post on schedule, unprompted |
| 5 | Onboarding | Manifest polished, announced in the team channel, persona tuned from the first real conversations |
| wk 2+ | One skill a week | Each announced by Flowie itself: "I can prep your meetings now — try 'prep me for ESL'" |

---

## Troubleshooting

**Flowie never answers in Teams.** Check `journalctl -u flowie -f` while you
send a message. No log line at all → the messaging endpoint is wrong or Caddy is
not proxying. A `tenant.rejected` line → `TENANT_ID` does not match your tenant.

**401s from Graph.** Admin consent was not granted, or the secret expired
(Entra defaults to 6–24 months — put the expiry in the RAID).

**"No conversation reference saved under 'john'."** Nobody has messaged Flowie
from that account yet, or `config/team.json` has no `aad`/name match for them.

**The 👍 does nothing.** The reactor is not in `APPROVERS`, or the reaction is on
a different message than the card. The refusal is in the audit table either way.

**Costs climbing.** `/healthz` reports the day's spend. Lower
`DAILY_BUDGET_USD`, or move a chatty skill to `MODEL_CHEAP`.

**"Authentication error" in the logs, or `npm run smoke` failing on every
turn.** That is the model, not Teams: check `ANTHROPIC_API_KEY` in `.env`.
Flowie's brain runs the Claude CLI bundled in `node_modules`, so `npm ci` must
have completed — a partial install shows up as a spawn failure instead.

**A tool the model tried to use was denied.** Look for `tool.denied` in the log
and a row in the audit table. Only the tools in `tools/` exist; anything else is
refused at the permission layer by design.

**Something has gone wrong and you want it to stop.** `FLOWIE_READ_ONLY=1` in
`.env`, `systemctl restart flowie`. It keeps answering questions and refuses
every write.
