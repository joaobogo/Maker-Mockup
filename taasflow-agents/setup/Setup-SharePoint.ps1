<#
.SYNOPSIS
  Creates the three SharePoint lists the agent fleet needs, with the right
  column types, and seeds the AgentState cursors.

.DESCRIPTION
  Replaces F2.3-F2.5 of docs/00-foundation.md — about 20 minutes of clicking,
  including one setting (plain text vs rich text on AgentState.Value) that is
  easy to get wrong and fails silently at runtime rather than at setup.

  Idempotent: existing lists and fields are left alone, existing AgentState
  keys are not overwritten. Safe to re-run.

.EXAMPLE
  # One-time, if you don't have PnP PowerShell:
  Install-Module PnP.PowerShell -Scope CurrentUser

  .\Setup-SharePoint.ps1

.NOTES
  PnP.PowerShell needs an Entra app registration for -Interactive on some
  tenants. If Connect-PnPOnline fails with AADSTS65001, run:
      Register-PnPEntraIDApp -ApplicationName "PnP PowerShell" -Tenant <tenant>.onmicrosoft.com -Interactive
  and pass the resulting client id as -ClientId below.
#>

[CmdletBinding()]
param(
    [string] $SiteUrl = "https://netorgft20277289.sharepoint.com/sites/FlowGroup",

    # Optional Entra app client id, if your tenant blocks the default PnP app.
    [string] $ClientId,

    # Cursors are seeded to this. Anything earlier just means a longer first
    # run; anything later silently skips that window of communication.
    [datetime] $CursorStart = (Get-Date).Date.AddDays(-1),

    # Bot 6 watches these. Add every domain you are responsible for,
    # client domains included -- it costs nothing per domain.
    [string[]] $Domains = @("taasflow.com")
)

$ErrorActionPreference = "Stop"

function Write-Step { param($m) Write-Host "  $m" -ForegroundColor Cyan }
function Write-Skip { param($m) Write-Host "  $m" -ForegroundColor DarkGray }
function Write-Done { param($m) Write-Host "  $m" -ForegroundColor Green }

if (-not (Get-Module -ListAvailable -Name PnP.PowerShell)) {
    throw "PnP.PowerShell is not installed. Run: Install-Module PnP.PowerShell -Scope CurrentUser"
}
Import-Module PnP.PowerShell -ErrorAction Stop

Write-Host "`nConnecting to $SiteUrl" -ForegroundColor White
$connectArgs = @{ Url = $SiteUrl; Interactive = $true }
if ($ClientId) { $connectArgs.ClientId = $ClientId }
Connect-PnPOnline @connectArgs

# --------------------------------------------------------------------------

function Ensure-List {
    param([string] $Title, [string] $TitleColumnRename)

    $list = Get-PnPList -Identity $Title -ErrorAction SilentlyContinue
    if ($list) {
        Write-Skip "list '$Title' already exists"
    }
    else {
        New-PnPList -Title $Title -Template GenericList -OnQuickLaunch | Out-Null
        Write-Done "created list '$Title'"
    }

    if ($TitleColumnRename) {
        # Reuse the built-in Title column rather than adding a parallel field:
        # Title is the only column guaranteed present and indexed, and the
        # flows filter on it (Title eq 'raid-updater-cursor').
        Set-PnPField -List $Title -Identity "Title" -Values @{ Title = $TitleColumnRename } | Out-Null
        Write-Done "  Title -> $TitleColumnRename"
    }
}

function Ensure-Field {
    param(
        [string] $List,
        [string] $Name,
        [string] $Type,
        [string[]] $Choices,
        [hashtable] $Values
    )

    $existing = Get-PnPField -List $List -Identity $Name -ErrorAction SilentlyContinue
    if ($existing) {
        Write-Skip "  field '$Name' already exists"
    }
    else {
        # Not $args -- that is an automatic variable in PowerShell.
        $fieldArgs = @{
            List        = $List
            DisplayName = $Name
            InternalName= $Name
            Type        = $Type
            AddToDefaultView = $true
        }
        if ($Choices) { $fieldArgs.Choices = $Choices }
        Add-PnPField @fieldArgs | Out-Null
        Write-Done "  + $Name ($Type)"
    }

    if ($Values) {
        Set-PnPField -List $List -Identity $Name -Values $Values | Out-Null
    }
}

# --- AgentState -----------------------------------------------------------

Write-Host "`nAgentState" -ForegroundColor White
Ensure-List -Title "AgentState" -TitleColumnRename "Key"

# RichText=$false is the whole reason this script exists. A rich text column
# wraps every value in <div> tags, and every cursor comparison and hash
# lookup in the fleet then fails against HTML it cannot see.
Ensure-Field -List "AgentState" -Name "Value" -Type Note `
             -Values @{ RichText = $false; NumberOfLines = 10 }

$cursor = $CursorStart.ToString("yyyy-MM-ddTHH:mm:ssZ")
$seed = [ordered]@{
    "raid-updater-cursor"         = $cursor
    "raid-updater-seen-hashes"    = ""
    "raid-updater-pending-writes" = "[]"
    "raid-updater-queue"          = "[]"
    "attio-sync-cursor"           = $cursor
    "attio-sync-ask-queue"        = "[]"
}

foreach ($key in $seed.Keys) {
    $found = Get-PnPListItem -List "AgentState" `
        -Query "<View><Query><Where><Eq><FieldRef Name='Title'/><Value Type='Text'>$key</Value></Eq></Where></Query></View>"
    if ($found) {
        # Never overwrite a live cursor -- that is how you lose a window of
        # communication permanently, or replay one you already processed.
        Write-Skip "  '$key' already set, left alone"
    }
    else {
        Add-PnPListItem -List "AgentState" -Values @{ Title = $key; Value = $seed[$key] } | Out-Null
        Write-Done "  seeded '$key'"
    }
}

# DNS baselines (dns-<domain>-<type>) are created by Bot 6 on its first run.
# Seeding them by hand would suppress the first-run alert you actually want.

# --- AgentLog -------------------------------------------------------------

Write-Host "`nAgentLog" -ForegroundColor White
Ensure-List -Title "AgentLog" -TitleColumnRename "Bot"
Ensure-Field -List "AgentLog" -Name "RunAt" -Type DateTime -Values @{ DisplayFormat = 1 }
Ensure-Field -List "AgentLog" -Name "Summary" -Type Note -Values @{ RichText = $false; NumberOfLines = 10 }
Ensure-Field -List "AgentLog" -Name "Status" -Type Choice -Choices @("ok", "failed", "skipped")

# --- Domains --------------------------------------------------------------

Write-Host "`nDomains" -ForegroundColor White
Ensure-List -Title "Domains" -TitleColumnRename "Domain"
Ensure-Field -List "Domains" -Name "Notes" -Type Note -Values @{ RichText = $false; NumberOfLines = 6 }

foreach ($d in $Domains) {
    $clean = $d.Trim().ToLower() -replace '^https?://', '' -replace '^www\.', '' -replace '/.*$', ''
    $found = Get-PnPListItem -List "Domains" `
        -Query "<View><Query><Where><Eq><FieldRef Name='Title'/><Value Type='Text'>$clean</Value></Eq></Where></Query></View>"
    if ($found) { Write-Skip "  '$clean' already listed" }
    else {
        Add-PnPListItem -List "Domains" -Values @{ Title = $clean } | Out-Null
        Write-Done "  + $clean"
    }
}

# --- Verify ---------------------------------------------------------------

Write-Host "`nVerifying" -ForegroundColor White
$ok = $true
foreach ($l in @("AgentState", "AgentLog", "Domains")) {
    $list = Get-PnPList -Identity $l -ErrorAction SilentlyContinue
    if ($list) { Write-Done "$l  ($($list.ItemCount) items)" }
    else { Write-Host "  MISSING: $l" -ForegroundColor Red; $ok = $false }
}

$valueField = Get-PnPField -List "AgentState" -Identity "Value"
if ($valueField.RichText) {
    Write-Host "  AgentState.Value is RICH TEXT -- fix before running any flow" -ForegroundColor Red
    $ok = $false
}
else {
    Write-Done "AgentState.Value is plain text"
}

Write-Host ""
if ($ok) {
    Write-Host "Lists ready. Next: environment variables (F2.6), then import the solution." -ForegroundColor Green
}
else {
    Write-Host "Finished with problems -- see red lines above." -ForegroundColor Red
    exit 1
}

Disconnect-PnPOnline
