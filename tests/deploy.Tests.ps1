#Requires -Version 5.1
<#
.SYNOPSIS
    Tests deploy\deploy.ps1 against a temporary fake repository and target.
.EXAMPLE
    .\tests\deploy.Tests.ps1
#>
[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$script:Failures = 0
$script:Output = ''
$shell = (Get-Process -Id $PID).Path
$source = Join-Path (Join-Path (Split-Path -Path $PSScriptRoot -Parent) 'deploy') 'deploy.ps1'
$temp = Join-Path ([System.IO.Path]::GetTempPath()) ('deploytest-' + [guid]::NewGuid().ToString('N'))
$repo = Join-Path $temp 'repo'
$target = Join-Path $temp 'target'
$deployScript = Join-Path (Join-Path $repo 'deploy') 'deploy.ps1'

function Check {
    param([string]$Name, [bool]$Condition)
    if ($Condition) { Write-Host "PASS  $Name" }
    else {
        Write-Host "FAIL  $Name"
        Write-Host $script:Output
        $script:Failures++
    }
}

function Get-TestPath {
    param([string]$Root, [string]$Relative)
    foreach ($part in $Relative.Split('/')) { $Root = Join-Path $Root $part }
    return $Root
}

function Set-TestFile {
    param([string]$Root, [string]$Relative, [string]$Content)
    $path = Get-TestPath $Root $Relative
    [void][System.IO.Directory]::CreateDirectory((Split-Path -Path $path -Parent))
    [System.IO.File]::WriteAllText($path, $Content)
}

function Read-Target {
    param([string]$Relative)
    $path = Get-TestPath $target $Relative
    if (-not [System.IO.File]::Exists($path)) { return $null }
    return [System.IO.File]::ReadAllText($path)
}

# One line per file and folder, with hash and timestamp.
function Get-Snapshot {
    param([string]$Root)
    if (-not (Test-Path -LiteralPath $Root)) { return '<missing>' }
    $lines = foreach ($item in (Get-ChildItem -LiteralPath $Root -Recurse -Force | Sort-Object FullName)) {
        if ($item.PSIsContainer) { "D $($item.FullName)" }
        else {
            "F $($item.FullName) $((Get-FileHash -LiteralPath $item.FullName).Hash) $($item.LastWriteTimeUtc.Ticks)"
        }
    }
    return (@($lines) -join "`n")
}

function Get-Secrets {
    $envFile = Get-Item -LiteralPath (Join-Path $target '.env') -Force
    return "$((Get-FileHash -LiteralPath $envFile.FullName).Hash) $($envFile.LastWriteTimeUtc.Ticks)`n" +
        (Get-Snapshot (Join-Path $target 'data'))
}

function Get-ReleaseNames {
    $root = Join-Path $target '_releases'
    if (-not (Test-Path -LiteralPath $root)) { return }
    Get-ChildItem -LiteralPath $root -Force | Sort-Object Name | ForEach-Object { $_.Name }
}

function Invoke-Deploy {
    param([string]$To = $target, [string[]]$Extra = @())
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $lines = & $shell -NoProfile -NonInteractive -File $deployScript -Target $To @Extra 2>&1
        $code = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previous }
    $script:Output = (@($lines) | ForEach-Object { "$_" }) -join "`n"
    return $code
}

try {
    [void][System.IO.Directory]::CreateDirectory((Split-Path -Path $deployScript -Parent))
    Copy-Item -LiteralPath $source -Destination $deployScript
    foreach ($name in @('Dockerfile', 'docker-compose.yml', 'requirements.txt', '.dockerignore', '.env.example', 'example.csv')) {
        Set-TestFile $repo $name "content of $name`n"
    }
    Set-TestFile $repo 'entrypoint.sh' "#!/bin/sh`r`necho start`r`n"
    Set-TestFile $repo 'app/main.py' "v1`n"
    Set-TestFile $repo 'app/sub/old.py' "old`n"
    Set-TestFile $repo 'app/__pycache__/main.cpython.pyc' 'x'
    Set-TestFile $repo 'app/stray.pyc' 'x'
    Set-TestFile $repo 'config/settings.yaml' "a: 1`n"
    Set-TestFile $repo 'docs/notes.txt' 'not deployed'

    # WhatIf on a target that does not exist yet
    $code = Invoke-Deploy -Extra '-WhatIf'
    Check 'WhatIf first deploy exits 0' ($code -eq 0)
    Check 'WhatIf does not create the target' (-not (Test-Path -LiteralPath $target))

    Set-TestFile $target '.env' 'SECRET=1'
    Set-TestFile $target 'data/db.sqlite' 'database'
    Set-TestFile $target 'data/uploads/a.txt' 'participant'
    $old = [datetime]::SpecifyKind([datetime]'2020-01-02T03:04:05', 'Utc')
    foreach ($file in @((Join-Path $target '.env'), (Get-TestPath $target 'data/db.sqlite'), (Get-TestPath $target 'data/uploads/a.txt'))) {
        [System.IO.File]::SetLastWriteTimeUtc($file, $old)
    }
    $secrets = Get-Secrets

    # First deploy
    $code = Invoke-Deploy
    Check 'first deploy exits 0' ($code -eq 0)
    Check 'first deploy copies files' ((Read-Target 'app/main.py') -eq "v1`n" -and (Read-Target 'app/sub/old.py') -eq "old`n")
    Check 'first deploy copies dot files' (($null -ne (Read-Target '.env.example')) -and ($null -ne (Read-Target '.dockerignore')))
    Check 'CRLF entrypoint.sh arrives with LF' ((Read-Target 'entrypoint.sh') -ceq "#!/bin/sh`necho start`n")
    Check 'pycache and pyc are skipped' (-not (Test-Path -LiteralPath (Get-TestPath $target 'app/__pycache__')) -and $null -eq (Read-Target 'app/stray.pyc'))
    Check 'other folders are not deployed' (-not (Test-Path -LiteralPath (Join-Path $target 'docs')) -and -not (Test-Path -LiteralPath (Join-Path $target 'deploy')))
    Check 'first deploy makes no release' (@(Get-ReleaseNames).Count -eq 0)
    Check 'existing .env: no copy instruction' ($script:Output -notmatch 'copy \.env\.example')

    # Re-run
    $before = Get-Snapshot $target
    $code = Invoke-Deploy
    Check "re-run prints 'No changes'" ($code -eq 0 -and $script:Output -match 'No changes')
    Check 're-run changes nothing' ((Get-Snapshot $target) -ceq $before)

    # Changed, new and removed files
    Set-TestFile $repo 'app/main.py' "v2`n"
    Set-TestFile $repo 'app/new.py' "new`n"
    Remove-Item -LiteralPath (Get-TestPath $repo 'app/sub/old.py')
    $before = Get-Snapshot $target
    $code = Invoke-Deploy -Extra '-WhatIf'
    Check 'WhatIf with changes writes nothing' ($code -eq 0 -and (Get-Snapshot $target) -ceq $before)
    $code = Invoke-Deploy
    Check 'update exits 0' ($code -eq 0)
    Check 'changed file is copied' ((Read-Target 'app/main.py') -eq "v2`n")
    Check 'new file is copied' ((Read-Target 'app/new.py') -eq "new`n")
    Check 'removed file and empty folder are removed' (-not (Test-Path -LiteralPath (Get-TestPath $target 'app/sub')))
    $releases = @(Get-ReleaseNames)
    Check 'one release with timestamp name' ($releases.Count -eq 1 -and $releases[0] -match '^\d{8}-\d{6}$')
    $release = Get-TestPath $target "_releases/$($releases[0])"
    Check 'release holds the previous state' ([System.IO.File]::ReadAllText((Get-TestPath $release 'app/main.py')) -eq "v1`n")
    Check 'release holds no .env or data' (-not (Test-Path -LiteralPath (Join-Path $release '.env')) -and -not (Test-Path -LiteralPath (Join-Path $release 'data')))

    # Third version, then two rollbacks
    Set-TestFile $repo 'app/main.py' "v3`n"
    $code = Invoke-Deploy
    Check 'second update exits 0' ($code -eq 0 -and @(Get-ReleaseNames).Count -eq 2)

    $before = Get-Snapshot $target
    $code = Invoke-Deploy -Extra '-Rollback', '-WhatIf'
    Check 'WhatIf rollback writes nothing' ($code -eq 0 -and (Get-Snapshot $target) -ceq $before)

    $code = Invoke-Deploy -Extra '-Rollback'
    Check 'rollback restores the newest release' ($code -eq 0 -and (Read-Target 'app/main.py') -eq "v2`n")
    Check 'rollback marks the release as restored' (@(Get-ReleaseNames | Where-Object { $_ -like '*-restored' }).Count -eq 1)
    $code = Invoke-Deploy -Extra '-Rollback'
    Check 'second rollback goes further back' ($code -eq 0 -and (Read-Target 'app/main.py') -eq "v1`n")
    Check 'rollback brings back removed files' ((Read-Target 'app/sub/old.py') -eq "old`n")
    Check 'rollback removes later files' ($null -eq (Read-Target 'app/new.py'))
    $before = Get-Snapshot $target
    $code = Invoke-Deploy -Extra '-Rollback'
    Check 'rollback without release fails and changes nothing' ($code -ne 0 -and (Get-Snapshot $target) -ceq $before)

    # Pruning
    foreach ($version in 4..7) {
        Set-TestFile $repo 'app/main.py' "v$version`n"
        $code = Invoke-Deploy -Extra '-KeepReleases', '2'
    }
    Check 'old releases are pruned' ($code -eq 0 -and @(Get-ReleaseNames).Count -eq 2)
    $code = Invoke-Deploy -Extra '-Rollback'
    Check 'newest release survives pruning' ($code -eq 0 -and (Read-Target 'app/main.py') -eq "v6`n")

    Check '.env and data are untouched' ((Get-Secrets) -ceq $secrets)

    # Missing source file
    $before = Get-Snapshot $target
    Set-TestFile $repo 'app/main.py' "v8`n"
    Remove-Item -LiteralPath (Join-Path $repo 'example.csv')
    $code = Invoke-Deploy
    Check 'missing source file fails before any change' ($code -ne 0 -and $script:Output -match 'example\.csv' -and (Get-Snapshot $target) -ceq $before)
    Set-TestFile $repo 'example.csv' "a,b`n"

    # Missing .env message
    $other = Join-Path $temp 'other'
    $code = Invoke-Deploy -To $other
    Check 'new target is created' ($code -eq 0 -and (Test-Path -LiteralPath (Join-Path $other 'Dockerfile')))
    Check 'missing .env is reported' ($script:Output -match 'copy \.env\.example')
    Check '.env is not created' (-not (Test-Path -LiteralPath (Join-Path $other '.env')))

    # Guards
    $repoBefore = Get-Snapshot $repo
    $driveRoot = [System.IO.Path]::GetPathRoot($temp)
    $guards = [ordered]@{
        'repo itself'         = $repo
        'folder inside repo'  = (Join-Path $repo 'app')
        'new folder in repo'  = (Join-Path $repo 'out')
        'repo via ..'         = (Get-TestPath $temp 'target/../repo')
        'filesystem root'     = $driveRoot
        'drive root'          = 'C:\'
        'share root'          = '\\nas.example\docker'
        'share root slash'    = '\\nas.example\docker\'
        'server only'         = '\\nas.example'
    }
    foreach ($guard in $guards.GetEnumerator()) {
        $code = Invoke-Deploy -To $guard.Value
        Check "guard: $($guard.Key)" ($code -ne 0 -and $script:Output -match 'Deploy failed: Target must not')
    }
    Check 'guards leave the repo unchanged' ((Get-Snapshot $repo) -ceq $repoBefore)
}
finally {
    if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Recurse -Force }
}

if ($script:Failures -gt 0) {
    Write-Host "$($script:Failures) check(s) failed."
    exit 1
}
Write-Host 'All checks passed.'
exit 0
