<#
.SYNOPSIS
    Provisions every SharePoint list, library, column and seed row that
    TaaSFlow Build Book 2 (Bots 7-17) depends on, and uploads the rubrics.

.DESCRIPTION
    Idempotent. Safe to re-run: existing lists and columns are left alone,
    missing ones are created, rubrics are always re-uploaded (the library is
    versioned, so overwrites are recoverable).

    Reads its schema from ../data/lists.json so the script and the docs can
    never drift apart.

.PREREQUISITES
    Install-Module PnP.PowerShell -Scope CurrentUser
    You need Site Owner on the target site.

.EXAMPLE
    ./Provision-TaaSFlow.ps1 -SiteUrl https://contoso.sharepoint.com/sites/TaaSFlow
    ./Provision-TaaSFlow.ps1 -SiteUrl https://... -WhatIf
#>

[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)]
    [string] $SiteUrl,

    [string] $KitRoot = (Split-Path $PSScriptRoot -Parent),

    # Skip the rubric upload (schema-only run).
    [switch] $SkipRubrics,

    # Skip AgentState / OnboardingTasks seed rows.
    [switch] $SkipSeed
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Write-Step { param([string]$Message) Write-Host "==> $Message" -ForegroundColor Cyan }
function Write-Ok   { param([string]$Message) Write-Host "    ok   $Message" -ForegroundColor Green }
function Write-Skip { param([string]$Message) Write-Host "    --   $Message" -ForegroundColor DarkGray }

# ---------------------------------------------------------------- load schema
$schemaPath = Join-Path $KitRoot 'data/lists.json'
if (-not (Test-Path $schemaPath)) { throw "Schema not found: $schemaPath" }
$schema = Get-Content $schemaPath -Raw | ConvertFrom-Json

# ---------------------------------------------------------------- connect
Write-Step "Connecting to $SiteUrl"
Connect-PnPOnline -Url $SiteUrl -Interactive
Write-Ok 'connected'

# ---------------------------------------------------------------- helpers
# These must be advanced functions: $PSCmdlet (and therefore ShouldProcess /
# -WhatIf) does not exist inside a plain function.
function Ensure-List {
    [CmdletBinding(SupportsShouldProcess)]
    param([string]$Title, [string]$Template)

    $existing = Get-PnPList -Identity $Title -ErrorAction SilentlyContinue
    if ($existing) { Write-Skip "list '$Title' already exists"; return $existing }

    if ($PSCmdlet.ShouldProcess($Title, "Create $Template")) {
        $list = New-PnPList -Title $Title -Template $Template -OnQuickLaunch
        Write-Ok "created list '$Title'"
        return $list
    }
}

function Ensure-Field {
    [CmdletBinding(SupportsShouldProcess)]
    param(
        [string]   $ListTitle,
        [string]   $Name,
        [string]   $Type,
        [string[]] $Choices
    )

    $existing = Get-PnPField -List $ListTitle -Identity $Name -ErrorAction SilentlyContinue
    if ($existing) { Write-Skip "  $ListTitle.$Name exists"; return }

    if (-not $PSCmdlet.ShouldProcess("$ListTitle.$Name", "Add $Type column")) { return }

    switch ($Type) {
        'Choice' {
            Add-PnPField -List $ListTitle -DisplayName $Name -InternalName $Name `
                         -Type Choice -Choices $Choices -AddToDefaultView | Out-Null
        }
        'Note' {
            Add-PnPField -List $ListTitle -DisplayName $Name -InternalName $Name `
                         -Type Note -AddToDefaultView | Out-Null
        }
        'Number'   { Add-PnPField -List $ListTitle -DisplayName $Name -InternalName $Name -Type Number   -AddToDefaultView | Out-Null }
        'DateTime' { Add-PnPField -List $ListTitle -DisplayName $Name -InternalName $Name -Type DateTime -AddToDefaultView | Out-Null }
        'Boolean'  { Add-PnPField -List $ListTitle -DisplayName $Name -InternalName $Name -Type Boolean  -AddToDefaultView | Out-Null }
        default    { Add-PnPField -List $ListTitle -DisplayName $Name -InternalName $Name -Type Text     -AddToDefaultView | Out-Null }
    }
    Write-Ok "  $ListTitle.$Name ($Type)"
}

# ---------------------------------------------------------------- libraries
Write-Step 'Document libraries'
foreach ($lib in $schema.documentLibraries) {
    Ensure-List -Title $lib.name -Template DocumentLibrary | Out-Null

    if ($lib.PSObject.Properties.Name -contains 'versioning' -and $lib.versioning) {
        if ($PSCmdlet.ShouldProcess($lib.name, 'Enable versioning')) {
            Set-PnPList -Identity $lib.name -EnableVersioning $true -MajorVersions 50
            Write-Ok "versioning on for '$($lib.name)'"
        }
    }
}

# ---------------------------------------------------------------- lists
Write-Step 'Lists and columns'
foreach ($list in $schema.lists) {
    Ensure-List -Title $list.name -Template GenericList | Out-Null

    foreach ($col in $list.columns) {
        $choices = if ($col.PSObject.Properties.Name -contains 'choices') { $col.choices } else { @() }
        Ensure-Field -ListTitle $list.name -Name $col.name -Type $col.type -Choices $choices
    }
}

# ---------------------------------------------------------------- rubrics
if (-not $SkipRubrics) {
    Write-Step 'Uploading rubrics'
    $rubricDir = Join-Path $KitRoot 'rubrics'
    $rubrics   = Get-ChildItem -Path $rubricDir -Filter '*.txt' -File

    if (-not $rubrics) { Write-Skip "no .txt files in $rubricDir" }

    foreach ($file in $rubrics) {
        if ($PSCmdlet.ShouldProcess($file.Name, 'Upload to /Rubrics')) {
            Add-PnPFile -Path $file.FullName -Folder 'Rubrics' | Out-Null
            Write-Ok $file.Name
        }
    }
} else {
    Write-Skip 'rubric upload skipped'
}

# ---------------------------------------------------------------- seed rows
if (-not $SkipSeed) {

    Write-Step 'Seeding AgentState'
    $agentState = Get-Content (Join-Path $KitRoot 'data/seed-agentstate.json') -Raw | ConvertFrom-Json
    foreach ($row in $agentState) {
        $existing = Get-PnPListItem -List 'AgentState' `
                        -Query "<View><Query><Where><Eq><FieldRef Name='Title'/><Value Type='Text'>$($row.Title)</Value></Eq></Where></Query></View>" `
                        -ErrorAction SilentlyContinue

        if ($existing) { Write-Skip "AgentState/$($row.Title) exists — left as-is"; continue }

        if ($PSCmdlet.ShouldProcess($row.Title, 'Add AgentState row')) {
            Add-PnPListItem -List 'AgentState' -Values @{
                Title     = $row.Title
                Value     = $row.Value
                UpdatedBy = 'provisioning-script'
                UpdatedAt = (Get-Date)
            } | Out-Null
            Write-Ok "AgentState/$($row.Title)"
        }
    }

    Write-Step 'Seeding OnboardingTasks'
    $tasks = Get-Content (Join-Path $KitRoot 'data/seed-onboarding-tasks.json') -Raw | ConvertFrom-Json
    $existingTasks = (Get-PnPListItem -List 'OnboardingTasks' -PageSize 500).FieldValues.Title

    foreach ($task in $tasks) {
        if ($existingTasks -contains $task.Title) { Write-Skip "OnboardingTasks/$($task.Title)"; continue }

        if ($PSCmdlet.ShouldProcess($task.Title, 'Add OnboardingTasks row')) {
            Add-PnPListItem -List 'OnboardingTasks' -Values @{
                Title         = $task.Title
                DueOffsetDays = $task.DueOffsetDays
                DefaultOwner  = $task.DefaultOwner
                AppliesIf     = $task.AppliesIf
                SortOrder     = $task.SortOrder
            } | Out-Null
            Write-Ok "OnboardingTasks/$($task.Title)"
        }
    }

} else {
    Write-Skip 'seed rows skipped'
}

# ---------------------------------------------------------------- done
Write-Host ''
Write-Step 'Provisioning complete'
Write-Host @'
Next, by hand (these cannot be scripted):
  1. AgentState/bot-alerts-channel  -> paste the Teams channel id for #bot-alerts
  2. AgentState/our-access-emails   -> confirm the three addresses are real
  3. Clients list                   -> add your existing clients (Domains, Owner,
                                       TeamsChannelId, Reports=weekly)
  4. Outlook                        -> create the 7 colour categories:
                                       CLIENT_ACTION LEAD APPROVAL WAITING
                                       URGENT INTERNAL FYI
  5. Outlook                        -> create the "Chases" mail folder
  6. Excel workbook                 -> tblWorkplan / tblWeeklyRAID / tblCRM,
                                       columns per data/lists.json
  7. Key Vault                      -> secret 'anthropic-api-key'
Then build the flows in the order given in flows/00-build-order.md
'@ -ForegroundColor Yellow

Disconnect-PnPOnline
