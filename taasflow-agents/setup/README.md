# Setup scripts

Run these on your own machine. They replace the parts of the foundation that
are pure clicking, and they're idempotent — re-running is safe.

---

## `Setup-SharePoint.ps1` — the three lists

Replaces [F2.3–F2.5](../docs/00-foundation.md). Creates `AgentState`,
`AgentLog` and `Domains` with the right column types, seeds the cursors, and
verifies the result.

```powershell
Install-Module PnP.PowerShell -Scope CurrentUser    # once
cd taasflow-agents\setup
.\Setup-SharePoint.ps1
```

A browser window opens for sign-in. Defaults point at the FlowGroup site
where the rubrics already live; override with `-SiteUrl` if you moved them.

Add your domains up front rather than later — Bot 6 costs nothing per domain
and the one you didn't add is the one that breaks:

```powershell
.\Setup-SharePoint.ps1 -Domains taasflow.com, clientone.com, clienttwo.com
```

**Why this exists rather than a checklist.** `AgentState.Value` has to be a
*plain text* multi-line column. If it's rich text, SharePoint wraps every
value in `<div>` tags, and every cursor comparison and hash lookup in the
fleet fails against HTML it can't see — at runtime, weeks later, not at
setup. The script sets `RichText = $false` and then asserts it at the end.

Existing lists, fields and AgentState keys are left untouched. A live cursor
is never overwritten: moving one forward loses a window of communication
permanently, moving one back replays work you already did.

### If sign-in fails

Some tenants block PnP's default app registration (`AADSTS65001`). Once:

```powershell
Register-PnPEntraIDApp -ApplicationName "PnP PowerShell" `
                       -Tenant taasflow.onmicrosoft.com -Interactive
.\Setup-SharePoint.ps1 -ClientId <the id it prints>
```

---

## Importing the solution

The portal is fine for this — Power Automate → Solutions → Import solution →
`solution/dist/TaaSFlowAgents_1_0_0_0.zip`. It's one wizard and it handles
connection binding, which is the fiddly part.

If you'd rather stay in a terminal, the Power Platform CLI does it:

```powershell
winget install Microsoft.PowerPlatformCLI
pac auth create
pac solution import --path ..\solution\dist\TaaSFlowAgents_1_0_0_0.zip
```

**This does not save you the environment variables.** They have to exist
before the import — the flows reference them by name, and an import that
can't resolve a reference lands the flow in a state you repair action by
action. The package doesn't carry environment-variable *definitions* as
solution components, so neither the portal nor `pac` can create them for
you. Five fields in the maker portal, two minutes:
[F2.6](../docs/00-foundation.md#f26-environment-variables----you).

`pac` also won't bind connections. If you use it, expect to open each flow
afterwards and pick connections anyway — which is most of what the portal
wizard was doing. Use `pac` if you want the import scripted for repeatable
redeploys; use the portal for the first one.

---

## What still has no script

- **The workbook** — three named tables plus `RowID` / `AttioID` / `Health`.
  Excel work, in Excel.
- **The `CRM-Followups` mail folder** (Bot 4) — new folder in Outlook, then
  grab its id with `GET /me/mailFolders?$top=100`.
- **Turning flows on.** Deliberately manual, one at a time, Bot 6 first.
