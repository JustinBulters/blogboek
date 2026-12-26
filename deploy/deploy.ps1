#Requires -Version 5.1
<#
.SYNOPSIS
    Copies the web app from this repository to a project folder on the NAS.

.DESCRIPTION
    Deploys an explicit allowlist of files and folders from the repository root to
    the target folder. Only new or changed files (by SHA256) are written. Files in
    app\ and config\ on the target that are no longer in the repository are removed.

    Before an existing deployment is changed, the deployed files are saved to
    <Target>\_releases\<yyyyMMdd-HHmmss>\ .

    The .env file in the target is never read or changed. The data\ folder is created
    when it does not exist, because Container Manager needs it, and is never touched after that.

.PARAMETER Target
    Project folder to deploy to. It must not be a drive root, a share root, the
    repository or a folder inside the repository.

.PARAMETER Rollback
    Restores the newest saved release and renames that release folder to end in
    '-restored', so that the next rollback goes one release further back.
    The current state is not saved first.

.PARAMETER KeepReleases
    Number of release folders to keep (1-50, default 5).

.EXAMPLE
    .\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek' -WhatIf

    Shows what would happen without writing anything.

.EXAMPLE
    .\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek'

    Deploys the current state of the repository.

.EXAMPLE
    .\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek' -Rollback

    Restores the previous release.

.EXAMPLE
    powershell.exe -ExecutionPolicy RemoteSigned -File .\deploy\deploy.ps1 -Target '\\nas.example\docker\blogboek'

    Runs the script from a command prompt.
#>
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'Medium')]
param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$Target,

    [switch]$Rollback,

    [ValidateRange(1, 50)]
    [int]$KeepReleases = 5
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# The allowlist. Nothing outside these entries is ever written to or removed.
$DeployFolders = @('app', 'config')
$DeployFiles = @('Dockerfile', 'docker-compose.yml', 'requirements.txt', 'entrypoint.sh',
    '.dockerignore', '.env.example', 'example.csv')
$LfFiles = @('entrypoint.sh')
# '@eaDir' holds Synology metadata and is left alone.
$SkipFolders = @('__pycache__', '@eaDir')
$ReleasePattern = '^\d{8}-\d{6}(-\d{2})?(-restored)?$'
$Cmdlet = $PSCmdlet
$PlannedFolders = @{}

function Join-Relative {
    param([string]$Root, [string]$Relative)
    $path = $Root
    foreach ($part in $Relative.Split('/')) { $path = Join-Path $path $part }
    return $path
}

function Test-ReparsePoint {
    param([string]$Path)
    $attributes = [System.IO.File]::GetAttributes($Path)
    return (($attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0)
}

function Add-FolderFiles {
    param($Files, [string]$Folder, [string]$Prefix, [bool]$RejectLinks)
    foreach ($path in [System.IO.Directory]::GetFiles($Folder)) {
        $name = [System.IO.Path]::GetFileName($path)
        if ($name -notlike '*.pyc') { $Files.Add("$Prefix/$name", $path) }
    }
    foreach ($path in [System.IO.Directory]::GetDirectories($Folder)) {
        $name = [System.IO.Path]::GetFileName($path)
        if ($SkipFolders -contains $name) { continue }
        if ($RejectLinks -and (Test-ReparsePoint $path)) { throw "Links are not supported: $path" }
        Add-FolderFiles -Files $Files -Folder $path -Prefix "$Prefix/$name" -RejectLinks $RejectLinks
    }
}

# Returns relative path (with '/') -> full path for all allowlisted files below Root.
function Get-AllowedFiles {
    # RejectLinks is used for the target: a link there could lead to .env or data\.
    # Not for the repository, where cloud sync tools mark folders as links.
    param([string]$Root, [switch]$RejectLinks)
    # Case sensitive: the container runs Linux, so a rename in case only matters.
    $files = New-Object 'System.Collections.Generic.Dictionary[string,string]' ([System.StringComparer]::Ordinal)
    foreach ($name in $DeployFiles) {
        $path = Join-Path $Root $name
        if ([System.IO.Directory]::Exists($path)) { throw "Expected a file but found a folder: $path" }
        if ([System.IO.File]::Exists($path)) {
            if ($RejectLinks -and (Test-ReparsePoint $path)) { throw "Links are not supported: $path" }
            $files.Add($name, $path)
        }
    }
    foreach ($name in $DeployFolders) {
        $path = Join-Path $Root $name
        if ([System.IO.File]::Exists($path)) { throw "Expected a folder but found a file: $path" }
        if ([System.IO.Directory]::Exists($path)) {
            if ($RejectLinks -and (Test-ReparsePoint $path)) { throw "Links are not supported: $path" }
            Add-FolderFiles -Files $files -Folder $path -Prefix $name -RejectLinks $RejectLinks
        }
    }
    return $files
}

# Returns the bytes as they must arrive on the target.
function Get-DeployBytes {
    param([string]$Path, [string]$Relative)
    $bytes = [System.IO.File]::ReadAllBytes($Path)
    if ($LfFiles -contains $Relative) {
        $result = New-Object System.IO.MemoryStream
        for ($i = 0; $i -lt $bytes.Length; $i++) {
            if ($bytes[$i] -eq 13 -and ($i + 1) -lt $bytes.Length -and $bytes[$i + 1] -eq 10) { continue }
            $result.WriteByte($bytes[$i])
        }
        $bytes = $result.ToArray()
    }
    return , $bytes
}

function Get-Sha256 {
    param([byte[]]$Bytes)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return [System.BitConverter]::ToString($sha.ComputeHash($Bytes)) }
    finally { $sha.Dispose() }
}

function Write-Bytes {
    param([string]$Path, [byte[]]$Bytes)
    # Not WriteAllBytes: on Windows that fails on hidden files, and a NAS may
    # report files starting with a dot as hidden.
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::Write)
    try {
        $stream.SetLength(0)
        $stream.Write($Bytes, 0, $Bytes.Length)
    }
    finally { $stream.Dispose() }
}

function New-Folder {
    param([string]$Path)
    if ([System.IO.Directory]::Exists($Path) -or $PlannedFolders.ContainsKey($Path)) { return }
    $PlannedFolders[$Path] = $true
    if ($Cmdlet.ShouldProcess($Path, 'Create folder')) {
        [void][System.IO.Directory]::CreateDirectory($Path)
    }
}

# Compares the wanted files with the target. Returns what must be copied and removed.
function Get-Plan {
    param($Wanted, $Current, [string]$Destination)
    $copy = @()
    foreach ($relative in ($Wanted.Keys | Sort-Object)) {
        $bytes = Get-DeployBytes -Path $Wanted[$relative] -Relative $relative
        if ($Current.ContainsKey($relative)) {
            $old = [System.IO.File]::ReadAllBytes($Current[$relative])
            if ((Get-Sha256 $old) -eq (Get-Sha256 $bytes)) { continue }
        }
        $copy += New-Object PSObject -Property @{
            Relative = $relative
            Path     = Join-Relative $Destination $relative
            Bytes    = $bytes
        }
    }
    $remove = @()
    foreach ($relative in ($Current.Keys | Sort-Object)) {
        # Only files inside app\ and config\ are ever removed.
        if ($relative.Contains('/') -and -not $Wanted.ContainsKey($relative)) {
            $remove += $Current[$relative]
        }
    }
    return New-Object PSObject -Property @{ Copy = @($copy); Remove = @($remove) }
}

function Invoke-Plan {
    param($Plan, [string]$Destination)
    # Removals go first, so that renames which differ only in case work.
    $gone = @{}
    $parents = @{}
    foreach ($path in $Plan.Remove) {
        if ($Cmdlet.ShouldProcess($path, 'Remove file')) { [System.IO.File]::Delete($path) }
        $gone[$path] = $true
        $parent = Split-Path -Path $path -Parent
        # Stop below the target, and keep app\ and config\ themselves.
        while ((Split-Path -Path $parent -Parent).Length -gt $Destination.Length) {
            $parents[$parent] = $true
            $parent = Split-Path -Path $parent -Parent
        }
    }
    foreach ($folder in ($parents.Keys | Sort-Object -Property Length -Descending)) {
        $left = @([System.IO.Directory]::GetFileSystemEntries($folder) | Where-Object { -not $gone.ContainsKey($_) })
        if ($left.Count -eq 0) {
            if ($Cmdlet.ShouldProcess($folder, 'Remove empty folder')) { [System.IO.Directory]::Delete($folder) }
            $gone[$folder] = $true
        }
    }
    foreach ($item in $Plan.Copy) {
        New-Folder (Split-Path -Path $item.Path -Parent)
        if ($Cmdlet.ShouldProcess($item.Path, 'Copy file')) { Write-Bytes -Path $item.Path -Bytes $item.Bytes }
    }
}

# Release folders, newest first. The names sort by time.
function Get-Releases {
    param([string]$ReleaseRoot)
    if (-not [System.IO.Directory]::Exists($ReleaseRoot)) { return }
    Get-ChildItem -LiteralPath $ReleaseRoot -Force |
        Where-Object { $_.PSIsContainer -and $_.Name -match $ReleasePattern } |
        Sort-Object -Property @{ Expression = { $_.Name -replace '-restored$', '' } } -Descending
}

function Save-Release {
    param($Current, [string]$ReleaseRoot)
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $name = $stamp
    $number = 1
    while ([System.IO.Directory]::Exists((Join-Path $ReleaseRoot $name)) -or
        [System.IO.Directory]::Exists((Join-Path $ReleaseRoot "$name-restored"))) {
        $number++
        $name = '{0}-{1:D2}' -f $stamp, $number
    }
    $final = Join-Path $ReleaseRoot $name
    if ($Cmdlet.ShouldProcess($final, "Save $($Current.Count) deployed files as a release")) {
        # Written under a temporary name, so that an incomplete copy is never restored.
        $partial = "$final.partial"
        foreach ($relative in $Current.Keys) {
            $path = Join-Relative $partial $relative
            [void][System.IO.Directory]::CreateDirectory((Split-Path -Path $path -Parent))
            Write-Bytes -Path $path -Bytes ([System.IO.File]::ReadAllBytes($Current[$relative]))
        }
        [System.IO.Directory]::Move($partial, $final)
    }
    elseif (-not $WhatIfPreference) {
        throw 'The current deployment was not saved, so nothing is changed.'
    }
    return $name
}

function Remove-OldReleases {
    param([string]$ReleaseRoot, [int]$Keep)
    foreach ($release in @(Get-Releases $ReleaseRoot | Select-Object -Skip $Keep)) {
        if ($Cmdlet.ShouldProcess($release.FullName, 'Remove old release')) {
            [System.IO.Directory]::Delete($release.FullName, $true)
        }
    }
}

function Resolve-Target {
    param([string]$Path, [string]$RepoRoot)
    if ($Path -match '^[\\/]{2}[^\\/]+([\\/]+[^\\/]+)?[\\/]*$') { throw "Target must not be a share root: $Path" }
    if ($Path -match '^[A-Za-z]:[\\/]*$') { throw "Target must not be a drive root: $Path" }

    $full = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
    $full = [System.IO.Path]::GetFullPath($full)
    $separators = [char[]]@('\', '/')
    $trimmed = $full.TrimEnd($separators)
    $root = ([string][System.IO.Path]::GetPathRoot($full)).TrimEnd($separators)
    if ($trimmed.Length -eq 0 -or $trimmed -eq $root -or $trimmed -match '^[A-Za-z]:$') {
        throw "Target must not be a drive root or share root: $Path"
    }

    $separator = [string][System.IO.Path]::DirectorySeparatorChar
    $repo = [System.IO.Path]::GetFullPath($RepoRoot).TrimEnd($separators)
    $ignoreCase = [System.StringComparison]::OrdinalIgnoreCase
    if (($trimmed + $separator).StartsWith($repo + $separator, $ignoreCase)) {
        throw "Target must not be the repository or a folder inside it: $Path"
    }
    foreach ($folder in $DeployFolders) {
        $inside = (Join-Path $trimmed $folder) + $separator
        if (($repo + $separator).StartsWith($inside, $ignoreCase)) {
            throw "The repository must not be inside '$folder' of the target: $Path"
        }
    }
    if ([System.IO.File]::Exists($trimmed)) { throw "Target is a file, not a folder: $Path" }
    return $trimmed
}

function Show-NextSteps {
    param([string]$Destination)
    Write-Host ''
    if ($WhatIfPreference) { Write-Host 'WhatIf: nothing was written. After a real run:' }
    else { Write-Host 'Next steps:' }
    # Only checks that the file exists; it is never read.
    if (-not (Test-Path -LiteralPath (Join-Path $Destination '.env'))) {
        Write-Host "- No .env found: copy .env.example to .env in '$Destination' and fill it in."
    }
    Write-Host '- In Container Manager, select the project and choose Build, then Start.'
    Write-Host '- Verify: open http://<nas-address>:<published-port>/healthz (port: see docker-compose.yml).'
    Write-Host "- Roll back: run this script with -Target '$Destination' -Rollback, then rebuild."
}

function Invoke-Deploy {
    $repoRoot = Split-Path -Path $PSScriptRoot -Parent
    $destination = Resolve-Target -Path $Target -RepoRoot $repoRoot
    $releaseRoot = Join-Path $destination '_releases'

    if ($Rollback) {
        $release = @(Get-Releases $releaseRoot | Where-Object { $_.Name -notlike '*-restored' }) |
            Select-Object -First 1
        if ($null -eq $release) { throw "No release to roll back to in: $releaseRoot" }
        $wanted = Get-AllowedFiles $release.FullName
        if ($wanted.Count -eq 0) { throw "Release is empty: $($release.FullName)" }
        Write-Host "Rolling back to release $($release.Name)."
    }
    else {
        $missing = @()
        foreach ($name in $DeployFolders) {
            if (-not [System.IO.Directory]::Exists((Join-Path $repoRoot $name))) { $missing += $name }
        }
        foreach ($name in $DeployFiles) {
            if (-not [System.IO.File]::Exists((Join-Path $repoRoot $name))) { $missing += $name }
        }
        if ($missing.Count -gt 0) { throw "Missing in the repository: $($missing -join ', ')" }
        $wanted = Get-AllowedFiles $repoRoot
    }

    $current = Get-AllowedFiles $destination -RejectLinks
    $plan = Get-Plan -Wanted $wanted -Current $current -Destination $destination
    $changes = $plan.Copy.Count + $plan.Remove.Count

    if ($Rollback) {
        Invoke-Plan -Plan $plan -Destination $destination
        $newName = "$($release.Name)-restored"
        if ($Cmdlet.ShouldProcess($release.FullName, "Rename release to $newName")) {
            [System.IO.Directory]::Move($release.FullName, (Join-Path $releaseRoot $newName))
        }
    }
    elseif ($changes -eq 0) {
        Write-Host 'No changes'
    }
    else {
        New-Folder $destination
        if ($current.Count -gt 0) { [void](Save-Release -Current $current -ReleaseRoot $releaseRoot) }
        Invoke-Plan -Plan $plan -Destination $destination
        Remove-OldReleases -ReleaseRoot $releaseRoot -Keep $KeepReleases
    }

    New-Folder (Join-Path $destination 'data')
    if (-not $WhatIfPreference) {
        Write-Host "Done: $($plan.Copy.Count) file(s) copied, $($plan.Remove.Count) removed."
    }
    Show-NextSteps -Destination $destination
}

try {
    Invoke-Deploy
}
catch {
    [Console]::Error.WriteLine("Deploy failed: $($_.Exception.Message)")
    exit 1
}
exit 0
