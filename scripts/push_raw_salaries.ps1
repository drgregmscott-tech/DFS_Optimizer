param(
    [switch]$Quiet,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$LogFile = Join-Path $RepoRoot "logs\local_push_watcher.log"

function Write-Log {
    param([string]$Message)
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "[$ts] $Message"
    if (-not $Quiet) {
        Write-Host $line
    }
    $logDir = Split-Path -Parent $LogFile
    if (-not (Test-Path $logDir)) {
        New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    }
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
}

Push-Location $RepoRoot
try {
    $statusLines = & git status --porcelain -- data/raw_salaries/
    if ($LASTEXITCODE -ne 0) {
        Write-Log "ERROR: git status failed (exit $LASTEXITCODE)."
        exit $LASTEXITCODE
    }

    $candidates = @()
    foreach ($line in $statusLines) {
        if ([string]::IsNullOrWhiteSpace($line) -or $line.Length -lt 4) { continue }
        $code = $line.Substring(0, 2)
        if ($code -match 'D') { continue }
        $relPath = $line.Substring(3).Trim().Trim('"').Replace('\', '/')
        # Strictly top-level data/raw_salaries/<file>.csv (ignore nested archive subfolders)
        if ($relPath -notmatch '^data/raw_salaries/[^/]+\.csv$') { continue }
        $fileName = [System.IO.Path]::GetFileName($relPath)
        if ($fileName -match '^(dk|fd)_(classic|showdown)_[A-Za-z0-9_-]+\.csv$') {
            $candidates += $relPath
        }
    }

    if ($candidates.Count -eq 0) {
        if (-not $Quiet) {
            Write-Host "No new or modified top-level raw salary CSVs found in data/raw_salaries/."
        }
        exit 0
    }

    $fileNames = ($candidates | ForEach-Object { [System.IO.Path]::GetFileName($_) }) -join ", "
    if ($DryRun) {
        Write-Host "[DryRun] Would stage, commit, and push: $fileNames"
        exit 0
    }

    Write-Log "Detected raw salary CSV(s): $fileNames"

    & git fetch origin main
    if ($LASTEXITCODE -ne 0) {
        Write-Log "ERROR: git fetch origin main failed (exit $LASTEXITCODE)."
        exit $LASTEXITCODE
    }

    & git pull --ff-only origin main
    if ($LASTEXITCODE -ne 0) {
        Write-Log "Fast-forward pull not possible; attempting rebase --autostash."
        & git pull --rebase --autostash origin main
        if ($LASTEXITCODE -ne 0) {
            Write-Log "ERROR: git pull --rebase --autostash failed (exit $LASTEXITCODE)."
            exit $LASTEXITCODE
        }
    }

    & git add -- @candidates
    if ($LASTEXITCODE -ne 0) {
        Write-Log "ERROR: git add failed (exit $LASTEXITCODE)."
        exit $LASTEXITCODE
    }

    & git diff --cached --quiet
    if ($LASTEXITCODE -eq 0) {
        Write-Log "No staged changes after git add; exiting."
        exit 0
    }

    $commitMsg = "Add raw salary CSV(s): $fileNames"
    & git commit -m $commitMsg
    if ($LASTEXITCODE -ne 0) {
        Write-Log "ERROR: git commit failed (exit $LASTEXITCODE)."
        exit $LASTEXITCODE
    }

    & git push origin main
    if ($LASTEXITCODE -ne 0) {
        Write-Log "First push failed; rebasing and retrying once."
        & git pull --rebase --autostash origin main
        & git push origin main
        if ($LASTEXITCODE -ne 0) {
            Write-Log "ERROR: git push failed after retry (exit $LASTEXITCODE)."
            exit $LASTEXITCODE
        }
    }

    Write-Log "SUCCESS: Pushed $fileNames. GitHub Actions 'Build Slate Pipeline' has been triggered."
    exit 0
}
finally {
    Pop-Location
}
