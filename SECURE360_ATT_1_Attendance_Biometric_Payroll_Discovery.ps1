#requires -Version 5.1
<#
SECURE360 ATT.1 - Attendance, Biometric and Payroll Architecture Discovery
Purpose:
  Read-only discovery of the existing SECURE360 attendance, biometric, shift,
  permissions and payroll implementation before any implementation changes.

Safety:
  - Does NOT connect to PostgreSQL or any other database.
  - Does NOT run Django commands, migrations, tests, or application code.
  - Does NOT modify source files, settings, database records, or payroll settings.
  - Writes only a timestamped evidence directory under the selected output root.
  - Computes SHA256 hashes for discovered source/configuration files.
  - Redacts likely secrets in text extracts.
Run from elevated or ordinary Windows PowerShell 5.1; elevation is not required.
#>

[CmdletBinding()]
param(
    [string]$ProjectRoot = 'D:\business\SECURE360',
    [string]$OutputRoot = 'D:\business\SECURE360_ATT_EVIDENCE',
    [int]$MaxFiles = 12000,
    [int]$MaxTextFileKB = 2048
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

function Write-Log {
    param([string]$Message)
    $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Write-Host $line
    Add-Content -LiteralPath $script:LogPath -Value $line -Encoding UTF8
}

function Get-RelativePath {
    param([string]$Base, [string]$Full)
    $baseFull = [System.IO.Path]::GetFullPath($Base).TrimEnd('\') + '\'
    $fullPath = [System.IO.Path]::GetFullPath($Full)
    if ($fullPath.StartsWith($baseFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        return $fullPath.Substring($baseFull.Length)
    }
    return $fullPath
}

function Protect-Text {
    param([string]$Text)
    $x = $Text
    $patterns = @(
        '(?im)(PASSWORD|PASSWD|SECRET_KEY|API_KEY|TOKEN|CLIENT_SECRET|PRIVATE_KEY)\s*([=:]\s*)(["'']?)[^,\s"'']+\3',
        '(?im)(DATABASE_URL|POSTGRES_URL)\s*([=:]\s*)(["'']?)[^,\s"'']+\3',
        '(?im)(password|secret|token)\s*=\s*[^;\s]+'
    )
    foreach ($pattern in $patterns) {
        $x = [regex]::Replace($x, $pattern, '$1$2[REDACTED]')
    }
    return $x
}

if (-not (Test-Path -LiteralPath $ProjectRoot -PathType Container)) {
    throw "Project root not found: $ProjectRoot"
}

$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$EvidenceDir = Join-Path $OutputRoot ("ATT_1_DISCOVERY_{0}" -f $stamp)
New-Item -ItemType Directory -Path $EvidenceDir -Force | Out-Null
$script:LogPath = Join-Path $EvidenceDir 'execution.log'
$null = New-Item -ItemType File -Path $script:LogPath -Force
$script:Errors = New-Object System.Collections.Generic.List[string]

Write-Log "START SECURE360 ATT.1 read-only discovery"
Write-Log "ProjectRoot=$ProjectRoot"
Write-Log "EvidenceDir=$EvidenceDir"
Write-Log "PowerShell=$($PSVersionTable.PSVersion)"
Write-Log "No database connection or application execution will be performed."

$excludeDirs = @(
    '.git', '.venv', 'venv', 'node_modules', '__pycache__',
    '.pytest_cache', '.mypy_cache', 'staticfiles', 'media',
    'dist', 'build', '.idea', '.vscode'
)
$extensions = @(
    '.py', '.ps1', '.psm1', '.sql', '.html', '.js', '.ts', '.json',
    '.yaml', '.yml', '.toml', '.ini', '.cfg', '.txt', '.md', '.xml',
    '.csv', '.env.example'
)

Write-Log 'Enumerating project files (excluding virtual environments and generated folders)...'
$allFiles = @(
    Get-ChildItem -LiteralPath $ProjectRoot -Recurse -File -Force -ErrorAction SilentlyContinue |
    Where-Object {
        $rel = Get-RelativePath -Base $ProjectRoot -Full $_.FullName
        $parts = $rel -split '[\\/]'
        $excluded = $false
        foreach ($part in $parts) {
            if ($excludeDirs -contains $part) { $excluded = $true; break }
        }
        (-not $excluded) -and (
            ($extensions -contains $_.Extension.ToLowerInvariant()) -or
            ($_.Name -match '^(manage\.py|Dockerfile|Procfile|Makefile)$')
        )
    } |
    Select-Object -First $MaxFiles
)

Write-Log ("Candidate files discovered: {0}" -f $allFiles.Count)
$hashRows = New-Object System.Collections.Generic.List[object]
$inventoryRows = New-Object System.Collections.Generic.List[object]
$keywordRows = New-Object System.Collections.Generic.List[object]
$keywordPattern = '(?i)attendance|biometric|fingerprint|shift|payroll|wage|salary|timesheet|clock.?in|clock.?out|check.?in|check.?out|roster|overtime|leave|absence|site.?assignment|tenant|organisation|organization|permission|403'

$readCount = 0
foreach ($file in $allFiles) {
    try {
        $rel = Get-RelativePath -Base $ProjectRoot -Full $file.FullName
        $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
        $hashRows.Add([pscustomobject]@{
            RelativePath = $rel
            LengthBytes = $file.Length
            LastWriteTimeUtc = $file.LastWriteTimeUtc.ToString('o')
            SHA256 = $hash
        })

        $inventoryRows.Add([pscustomobject]@{
            RelativePath = $rel
            Extension = $file.Extension
            LengthBytes = $file.Length
            LastWriteTimeUtc = $file.LastWriteTimeUtc.ToString('o')
        })

        if ($file.Length -le ($MaxTextFileKB * 1KB) -and $file.Extension -match '^\.(py|ps1|psm1|sql|html|js|ts|json|ya?ml|toml|ini|cfg|txt|md|xml)$') {
            $readCount++
            $content = [System.IO.File]::ReadAllText($file.FullName)
            $safeContent = Protect-Text -Text $content
            $lines = $safeContent -split "`r?`n"
            for ($i = 0; $i -lt $lines.Count; $i++) {
                if ($lines[$i] -match $keywordPattern) {
                    $snippet = $lines[$i].Trim()
                    if ($snippet.Length -gt 320) { $snippet = $snippet.Substring(0,320) + '...' }
                    $keywordRows.Add([pscustomobject]@{
                        RelativePath = $rel
                        LineNumber = $i + 1
                                            $matchCategory = 'Access/Other'
                    if ($lines[$i] -match '(?i)attendance|clock.?in|clock.?out|check.?in|check.?out|timesheet') {
                        $matchCategory = 'Attendance'
                    }
                    elseif ($lines[$i] -match '(?i)biometric|fingerprint') {
                        $matchCategory = 'Biometric'
                    }
                    elseif ($lines[$i] -match '(?i)shift|roster|overtime') {
                        $matchCategory = 'Shift'
                    }
                    elseif ($lines[$i] -match '(?i)payroll|wage|salary') {
                        $matchCategory = 'Payroll'
                    }
                    elseif ($lines[$i] -match '(?i)tenant|organisation|organization') {
                        $matchCategory = 'Tenant'
                    }
MatchCategory = $matchCategory
                        Snippet = $snippet
                    })
                }
            }
        }
    }
    catch {
        $script:Errors.Add(("{0}: {1}" -f $file.FullName, $_.Exception.Message))
    }
}

$inventoryRows | Export-Csv -LiteralPath (Join-Path $EvidenceDir 'file_inventory.csv') -NoTypeInformation -Encoding UTF8
$hashRows | Export-Csv -LiteralPath (Join-Path $EvidenceDir 'source_sha256_manifest.csv') -NoTypeInformation -Encoding UTF8
$keywordRows | Export-Csv -LiteralPath (Join-Path $EvidenceDir 'architecture_keyword_findings.csv') -NoTypeInformation -Encoding UTF8

# Identify likely Django apps and important project entry points.
$importantNames = @(
    'manage.py', 'settings.py', 'urls.py', 'models.py', 'admin.py',
    'apps.py', 'permissions.py', 'middleware.py', 'views.py',
    'forms.py', 'serializers.py', 'tasks.py'
)
$importantRows = foreach ($f in $allFiles | Where-Object { $importantNames -contains $_.Name }) {
    [pscustomobject]@{
        RelativePath = Get-RelativePath -Base $ProjectRoot -Full $f.FullName
        FileName = $f.Name
        LengthBytes = $f.Length
    }
}
$importantRows | Export-Csv -LiteralPath (Join-Path $EvidenceDir 'django_entrypoints.csv') -NoTypeInformation -Encoding UTF8

# Migration inventory only; migration files are not executed.
$migrationRows = foreach ($f in $allFiles | Where-Object {
    $_.FullName -match '[\\/]migrations[\\/]' -and $_.Extension -eq '.py'
}) {
    [pscustomobject]@{
        RelativePath = Get-RelativePath -Base $ProjectRoot -Full $f.FullName
        FileName = $f.Name
        LengthBytes = $f.Length
        SHA256 = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash
    }
}
$migrationRows | Export-Csv -LiteralPath (Join-Path $EvidenceDir 'migration_inventory.csv') -NoTypeInformation -Encoding UTF8

# Git metadata is read-only and optional.
$gitStatus = 'NOT_CHECKED'
$gitOutput = @()
$gitExe = Get-Command git.exe -ErrorAction SilentlyContinue
if ($gitExe) {
    Push-Location $ProjectRoot
    try {
        $gitOutput = @(& git.exe status --short --branch 2>&1)
        if ($LASTEXITCODE -eq 0) { $gitStatus = 'AVAILABLE' } else { $gitStatus = 'UNAVAILABLE_OR_NOT_REPOSITORY' }
    }
    catch { $gitStatus = 'ERROR: ' + $_.Exception.Message }
    finally { Pop-Location }
}
$gitOutput | Out-File -LiteralPath (Join-Path $EvidenceDir 'git_status_readonly.txt') -Encoding UTF8

# Environment indicators: names only, never values.
$envNames = @()
$envFiles = @('.env', '.env.local', '.env.production', '.env.example')
foreach ($name in $envFiles) {
    $candidate = Join-Path $ProjectRoot $name
    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
        $envNames += [pscustomobject]@{
            File = $name
            Present = $true
            Note = 'Presence recorded; contents intentionally not collected.'
        }
    }
}
$envNames | Export-Csv -LiteralPath (Join-Path $EvidenceDir 'environment_file_presence.csv') -NoTypeInformation -Encoding UTF8

# Summary counts and safety declaration.
$categoryCounts = $keywordRows | Group-Object MatchCategory | ForEach-Object {
    [pscustomobject]@{ Category = $_.Name; FindingLines = $_.Count }
}
$categoryCounts | Export-Csv -LiteralPath (Join-Path $EvidenceDir 'finding_category_counts.csv') -NoTypeInformation -Encoding UTF8

$summary = [ordered]@{
    Project = 'SECURE360'
    Stage = 'ATT.1'
    StageName = 'Attendance, Biometric and Payroll Architecture Discovery'
    Result = if ($script:Errors.Count -eq 0 -and $allFiles.Count -gt 0) { 'DISCOVERY_COMPLETED_READ_ONLY' } else { 'DISCOVERY_COMPLETED_WITH_WARNINGS' }
    StartedOrGeneratedAtLocal = (Get-Date).ToString('o')
    ProjectRoot = [System.IO.Path]::GetFullPath($ProjectRoot)
    EvidenceDirectory = [System.IO.Path]::GetFullPath($EvidenceDir)
    PowerShellVersion = $PSVersionTable.PSVersion.ToString()
    FilesInventoried = $inventoryRows.Count
    FilesHashed = $hashRows.Count
    TextFilesScanned = $readCount
    KeywordFindingLines = $keywordRows.Count
    MigrationFilesInventoried = @($migrationRows).Count
    GitStatus = $gitStatus
    Errors = $script:Errors.Count
    DatabaseConnected = $false
    DjangoCommandsExecuted = $false
    MigrationsExecuted = $false
    SourceFilesModified = $false
    PayrollSettingsModified = $false
    DatabaseModified = $false
    Notes = @(
        'This is discovery evidence, not an implementation PASS.',
        'No database connection was made; database schema/runtime state remains unverified.',
        'Fingerprint hardware compatibility and SDK availability require separate device/vendor confirmation.',
        'Keyword findings are leads for review, not proof that a feature is implemented.'
    )
}
$summary | ConvertTo-Json -Depth 6 | Out-File -LiteralPath (Join-Path $EvidenceDir 'ATT_1_summary.json') -Encoding UTF8

if ($script:Errors.Count -gt 0) {
    $script:Errors | Out-File -LiteralPath (Join-Path $EvidenceDir 'read_errors.txt') -Encoding UTF8
}

# Seal evidence files with a final manifest (manifest does not hash itself).
$evidenceManifest = @(
    Get-ChildItem -LiteralPath $EvidenceDir -File |
    Where-Object { $_.Name -ne 'evidence_sha256_manifest.csv' } |
    ForEach-Object {
        [pscustomobject]@{
            File = $_.Name
            LengthBytes = $_.Length
            SHA256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash
        }
    }
)
$evidenceManifest | Export-Csv -LiteralPath (Join-Path $EvidenceDir 'evidence_sha256_manifest.csv') -NoTypeInformation -Encoding UTF8

Write-Log "Completed. Files inventoried=$($inventoryRows.Count); hashed=$($hashRows.Count); text scanned=$readCount; findings=$($keywordRows.Count); errors=$($script:Errors.Count)."
Write-Log "Result=$($summary.Result)"
Write-Log "Evidence directory: $EvidenceDir"
Write-Host ''
Write-Host 'ATT.1 READ-ONLY DISCOVERY COMPLETE' -ForegroundColor Green
Write-Host "Evidence: $EvidenceDir"
Write-Host 'Review ATT_1_summary.json, architecture_keyword_findings.csv, and source_sha256_manifest.csv.'
Write-Host 'Do not proceed to implementation until the evidence is reviewed and the target design is accepted.'
