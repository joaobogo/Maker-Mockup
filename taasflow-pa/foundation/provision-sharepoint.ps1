<#
.SYNOPSIS
  Provisions the SharePoint foundation that PA Build Book 3 (Bots 18-25) depends on.

.DESCRIPTION
  Idempotent. Safe to re-run: every list, column and folder is created only if missing,
  and existing items are left alone. Run it after Books 1-2 have created Clients / RAID /
  AgentState / AgentLog; it will create those too if they are absent, with the minimum
  schema Book 3 needs.

.REQUIREMENTS
  PnP.PowerShell 2.x   ->  Install-Module PnP.PowerShell -Scope CurrentUser
  An Entra app registration for PnP (Register-PnPEntraIDApp) or interactive login.

.EXAMPLE
  ./provision-sharepoint.ps1 -SiteUrl https://contoso.sharepoint.com/sites/TaaSFlow -WhatIf
  ./provision-sharepoint.ps1 -SiteUrl https://contoso.sharepoint.com/sites/TaaSFlow -SeedHighlander
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [Parameter(Mandatory = $true)][string]$SiteUrl,
    [string]$ClientId,
    [switch]$SeedHighlander
)

$ErrorActionPreference = 'Stop'
$script:Created = @()
$script:Skipped = @()

function Write-Step { param($m) Write-Host "  -> $m" -ForegroundColor DarkGray }
function Note-Created { param($m) $script:Created += $m; Write-Host "  + $m" -ForegroundColor Green }
function Note-Skipped { param($m) $script:Skipped += $m; Write-Step "$m already exists" }

# ---------------------------------------------------------------- connect
Write-Host "`nConnecting to $SiteUrl" -ForegroundColor Cyan
if ($ClientId) { Connect-PnPOnline -Url $SiteUrl -Interactive -ClientId $ClientId }
else { Connect-PnPOnline -Url $SiteUrl -Interactive }

# ---------------------------------------------------------------- helpers
function Ensure-List {
    param([string]$Title, [string]$Template = 'GenericList', [string]$Url)
    $existing = Get-PnPList -Identity $Title -ErrorAction SilentlyContinue
    if ($existing) { Note-Skipped "List '$Title'"; return $existing }
    if ($PSCmdlet.ShouldProcess($Title, 'Create list')) {
        $l = New-PnPList -Title $Title -Template $Template -OnQuickLaunch:$false
        Note-Created "List '$Title'"
        return $l
    }
}

function Ensure-Field {
    param(
        [string]$List, [string]$InternalName, [string]$DisplayName,
        [ValidateSet('Text','Note','Number','Boolean','DateTime','Choice','User','Lookup','URL')]
        [string]$Type = 'Text',
        [string[]]$Choices,
        [string]$LookupList,
        [switch]$Required,
        [switch]$EnforceUnique,
        [switch]$Indexed
    )
    $f = Get-PnPField -List $List -Identity $InternalName -ErrorAction SilentlyContinue
    if ($f) { Note-Skipped "  $List.$InternalName"; return }
    if (-not $PSCmdlet.ShouldProcess("$List.$InternalName", 'Add field')) { return }

    switch ($Type) {
        'Choice' {
            Add-PnPField -List $List -DisplayName $DisplayName -InternalName $InternalName `
                -Type Choice -Choices $Choices -AddToDefaultView | Out-Null
        }
        'Lookup' {
            $target = Get-PnPList -Identity $LookupList
            $xml = "<Field Type='Lookup' DisplayName='$DisplayName' Name='$InternalName' " +
                   "StaticName='$InternalName' List='{$($target.Id)}' ShowField='Title' />"
            Add-PnPFieldFromXml -List $List -FieldXml $xml | Out-Null
        }
        default {
            Add-PnPField -List $List -DisplayName $DisplayName -InternalName $InternalName `
                -Type $Type -AddToDefaultView | Out-Null
        }
    }
    if ($Required)      { Set-PnPField -List $List -Identity $InternalName -Values @{ Required = $true } }
    if ($EnforceUnique) {
        Set-PnPField -List $List -Identity $InternalName -Values @{ Indexed = $true }
        Set-PnPField -List $List -Identity $InternalName -Values @{ EnforceUniqueValues = $true }
    }
    elseif ($Indexed)   { Set-PnPField -List $List -Identity $InternalName -Values @{ Indexed = $true } }
    Note-Created "  $List.$InternalName ($Type)"
}

function Ensure-Folder {
    param([string]$Path)   # e.g. AgentFiles/GBP-Queue/highlander/pending
    $parts = $Path.Trim('/').Split('/')
    $lib = $parts[0]
    $current = $lib
    for ($i = 1; $i -lt $parts.Count; $i++) {
        $next = "$current/$($parts[$i])"
        $existing = Get-PnPFolder -Url $next -ErrorAction SilentlyContinue
        if ($existing) { $current = $next; continue }
        if ($PSCmdlet.ShouldProcess($next, 'Create folder')) {
            Add-PnPFolder -Name $parts[$i] -Folder $current | Out-Null
            Note-Created "Folder /$next"
        }
        $current = $next
    }
}

# ---------------------------------------------------------------- 1. core lists
Write-Host "`n[1/5] Core lists" -ForegroundColor Cyan

Ensure-List -Title 'Clients' | Out-Null
Ensure-Field -List Clients -InternalName Slug             -DisplayName 'Slug'              -Type Text -Required -EnforceUnique
Ensure-Field -List Clients -InternalName ClientType       -DisplayName 'Type'              -Type Choice -Choices 'local','national','ecom','internal'
Ensure-Field -List Clients -InternalName Active           -DisplayName 'Active'            -Type Boolean
Ensure-Field -List Clients -InternalName AccountOwner     -DisplayName 'Account Owner'     -Type User
Ensure-Field -List Clients -InternalName Domain           -DisplayName 'Domain'            -Type Text
Ensure-Field -List Clients -InternalName ProductionDomain -DisplayName 'Production Domain' -Type Text
Ensure-Field -List Clients -InternalName GBP_PlaceID      -DisplayName 'GBP Place ID'      -Type Text
Ensure-Field -List Clients -InternalName GBP_Name         -DisplayName 'GBP Name'          -Type Text
Ensure-Field -List Clients -InternalName CanonicalPhone   -DisplayName 'Canonical Phone'   -Type Text
Ensure-Field -List Clients -InternalName AdsAccountID     -DisplayName 'Ads Account ID'    -Type Text
Ensure-Field -List Clients -InternalName AdsIsLSA         -DisplayName 'Ads is LSA'        -Type Boolean
Ensure-Field -List Clients -InternalName AttioCompanyID   -DisplayName 'Attio Company ID'  -Type Text
Ensure-Field -List Clients -InternalName ApolloSequenceIDs -DisplayName 'Apollo Sequence IDs' -Type Note
Ensure-Field -List Clients -InternalName NotionRootPageID -DisplayName 'Notion Root Page'  -Type Text
foreach ($b in 18..25) {
    Ensure-Field -List Clients -InternalName "Bot${b}_Enabled" -DisplayName "Bot $b enabled" -Type Boolean
}

Ensure-List -Title 'Keywords' | Out-Null
Ensure-Field -List Keywords -InternalName KwClient  -DisplayName 'Client'   -Type Lookup -LookupList 'Clients' -Indexed
Ensure-Field -List Keywords -InternalName City      -DisplayName 'City'     -Type Text
Ensure-Field -List Keywords -InternalName StateCode -DisplayName 'State'    -Type Text
Ensure-Field -List Keywords -InternalName KwType    -DisplayName 'Type'     -Type Choice -Choices 'maps','organic'
Ensure-Field -List Keywords -InternalName Active    -DisplayName 'Active'   -Type Boolean
Ensure-Field -List Keywords -InternalName Priority  -DisplayName 'Priority' -Type Number

Ensure-List -Title 'AgentState' | Out-Null
Ensure-Field -List AgentState -InternalName StateValue -DisplayName 'Value'      -Type Note -EnforceUnique:$false
Ensure-Field -List AgentState -InternalName UpdatedAt  -DisplayName 'Updated At' -Type DateTime
# Title is the key and must be unique - AgentState is a KV store, not a log.
Set-PnPField -List AgentState -Identity 'Title' -Values @{ Indexed = $true }
Set-PnPField -List AgentState -Identity 'Title' -Values @{ EnforceUniqueValues = $true }

Ensure-List -Title 'AgentLog' | Out-Null
Ensure-Field -List AgentLog -InternalName Bot        -DisplayName 'Bot'         -Type Text -Indexed
Ensure-Field -List AgentLog -InternalName RunId      -DisplayName 'Run Id'      -Type Text
Ensure-Field -List AgentLog -InternalName LogClient  -DisplayName 'Client'      -Type Text
Ensure-Field -List AgentLog -InternalName Action     -DisplayName 'Action'      -Type Text
Ensure-Field -List AgentLog -InternalName Status     -DisplayName 'Status'      -Type Choice -Choices 'ok','warn','fail','skip'
Ensure-Field -List AgentLog -InternalName DurationMs -DisplayName 'Duration ms' -Type Number
Ensure-Field -List AgentLog -InternalName TokensIn   -DisplayName 'Tokens In'   -Type Number
Ensure-Field -List AgentLog -InternalName TokensOut  -DisplayName 'Tokens Out'  -Type Number
Ensure-Field -List AgentLog -InternalName CostUSD    -DisplayName 'Cost USD'    -Type Number
Ensure-Field -List AgentLog -InternalName Message    -DisplayName 'Message'     -Type Note

Ensure-List -Title 'RAID' | Out-Null
Ensure-Field -List RAID -InternalName RaidClient -DisplayName 'Client' -Type Lookup -LookupList 'Clients' -Indexed
Ensure-Field -List RAID -InternalName RaidType   -DisplayName 'Type'   -Type Choice -Choices 'Risk','Action','Issue','Decision'
Ensure-Field -List RAID -InternalName Status     -DisplayName 'Status' -Type Choice -Choices 'Open','In Progress','Blocked','Done'
Ensure-Field -List RAID -InternalName Owner      -DisplayName 'Owner'  -Type User
Ensure-Field -List RAID -InternalName Due        -DisplayName 'Due'    -Type DateTime
Ensure-Field -List RAID -InternalName Source     -DisplayName 'Source' -Type Text
Ensure-Field -List RAID -InternalName Notes      -DisplayName 'Notes'  -Type Note

# ---------------------------------------------------------------- 2. library
Write-Host "`n[2/5] Document library" -ForegroundColor Cyan
$lib = Get-PnPList -Identity 'AgentFiles' -ErrorAction SilentlyContinue
if (-not $lib) {
    if ($PSCmdlet.ShouldProcess('AgentFiles', 'Create document library')) {
        New-PnPList -Title 'AgentFiles' -Template DocumentLibrary -OnQuickLaunch:$false | Out-Null
        Note-Created "Library 'AgentFiles'"
    }
} else { Note-Skipped "Library 'AgentFiles'" }

foreach ($root in 'GBP-Queue', 'Reviews', 'QA', 'Reports') { Ensure-Folder "AgentFiles/$root" }

# ---------------------------------------------------------------- 3. per-client folders
Write-Host "`n[3/5] Per-client folders" -ForegroundColor Cyan
$clients = Get-PnPListItem -List 'Clients' -PageSize 500 -ErrorAction SilentlyContinue
if (-not $clients) { Write-Step 'No clients yet - re-run after seeding the Clients list.' }
foreach ($c in $clients) {
    $slug = $c.FieldValues['Slug']
    if (-not $slug) { Write-Warning "Client '$($c.FieldValues['Title'])' has no Slug - skipped"; continue }
    Ensure-Folder "AgentFiles/GBP-Queue/$slug/pending"
    Ensure-Folder "AgentFiles/GBP-Queue/$slug/posted"
    Ensure-Folder "AgentFiles/Reviews/$slug/pending"
    Ensure-Folder "AgentFiles/Reviews/$slug/sent"
    Ensure-Folder "AgentFiles/QA/$slug"
    Ensure-Folder "AgentFiles/Reports/$slug"
}

# ---------------------------------------------------------------- 4. metrics workbook
Write-Host "`n[4/5] Metrics workbook" -ForegroundColor Cyan
$wb = Get-PnPFile -Url 'AgentFiles/Metrics.xlsx' -ErrorAction SilentlyContinue
if ($wb) { Note-Skipped 'Metrics.xlsx' }
else {
    $local = Join-Path $PSScriptRoot '../build/Metrics.xlsx'
    if (Test-Path $local) {
        if ($PSCmdlet.ShouldProcess('Metrics.xlsx', 'Upload')) {
            Add-PnPFile -Path $local -Folder 'AgentFiles' | Out-Null
            Note-Created 'Metrics.xlsx (with tblRanks / tblReviews / tblAds)'
        }
    } else {
        Write-Warning "build/Metrics.xlsx not found. Run: python3 tools/make-metrics-workbook.py"
    }
}

# ---------------------------------------------------------------- 5. optional seed
if ($SeedHighlander) {
    Write-Host "`n[5/5] Seeding Highlander example rows" -ForegroundColor Cyan
    $seed = Join-Path $PSScriptRoot 'seed/highlander-keywords.csv'
    if (-not (Test-Path $seed)) { Write-Warning "Seed file missing: $seed" }
    else {
        $client = Get-PnPListItem -List 'Clients' -Query `
            "<View><Query><Where><Eq><FieldRef Name='Slug'/><Value Type='Text'>highlander</Value></Eq></Where></Query></View>"
        if (-not $client) { Write-Warning "No client with Slug 'highlander' - create it first, then re-run." }
        else {
            $existing = Get-PnPListItem -List 'Keywords' -PageSize 500 |
                ForEach-Object { "$($_.FieldValues['Title'])|$($_.FieldValues['City'])|$($_.FieldValues['KwType'])" }
            foreach ($row in Import-Csv $seed) {
                $key = "$($row.Keyword)|$($row.City)|$($row.Type)"
                if ($existing -contains $key) { Note-Skipped "Keyword $key"; continue }
                if ($PSCmdlet.ShouldProcess($key, 'Add keyword')) {
                    Add-PnPListItem -List 'Keywords' -Values @{
                        Title = $row.Keyword; KwClient = $client[0].Id; City = $row.City
                        StateCode = $row.State; KwType = $row.Type; Active = $true
                        Priority = [int]$row.Priority
                    } | Out-Null
                    Note-Created "Keyword $key"
                }
            }
        }
    }
} else { Write-Host "`n[5/5] Seed skipped (pass -SeedHighlander to load the example keywords)" -ForegroundColor Cyan }

# ---------------------------------------------------------------- summary
Write-Host "`n================ SUMMARY ================" -ForegroundColor Cyan
Write-Host ("Created: {0}" -f $script:Created.Count) -ForegroundColor Green
Write-Host ("Already present: {0}" -f $script:Skipped.Count) -ForegroundColor DarkGray
Write-Host @"

Next:
  1. Fill in Clients: Slug, Type, ProductionDomain, GBP_PlaceID, CanonicalPhone, AccountOwner.
  2. Create the environment variables in foundation/environment-variables.md.
  3. Import flows in order: 23, 19, 20, 21, 24, 25, 22a, 18.
"@ -ForegroundColor White

Disconnect-PnPOnline
