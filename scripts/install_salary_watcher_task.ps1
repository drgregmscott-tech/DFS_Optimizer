param(
    [string[]]$Times = @("09:00", "17:00"),
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$TaskName = "NFL_DFS_Push_Raw_Salaries"
$ScriptPath = Join-Path $PSScriptRoot "push_raw_salaries.ps1"

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Removed scheduled task '$TaskName'."
    } else {
        Write-Host "Scheduled task '$TaskName' was not found."
    }
    exit 0
}

if (-not (Test-Path $ScriptPath)) {
    throw "Cannot find $ScriptPath"
}

$Days = @("Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
$Triggers = @()
foreach ($t in $Times) {
    $Triggers += New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Days -At $t
}

$Action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$ScriptPath`" -Quiet"

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries

$Description = "Checks NFL DFS_Optimizer data/raw_salaries for new DK/FD CSVs Tue-Sat and pushes to trigger GitHub Actions."

Write-Host "Installing scheduled task '$TaskName' (Tue-Sat at $($Times -join ', '))..."
Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Triggers `
    -Settings $Settings `
    -Description $Description `
    -Force | Out-Null

Write-Host "Installed! Verifying task:"
Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State | Format-Table -AutoSize
Get-ScheduledTaskInfo -TaskName $TaskName | Select-Object NextRunTime, LastRunTime, LastTaskResult | Format-Table -AutoSize
