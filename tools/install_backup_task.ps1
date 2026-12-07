# Register (or update) a daily backup task. Run in an elevated PowerShell:
#   powershell -ExecutionPolicy Bypass -File tools\install_backup_task.ps1
# Optional: -Time 21:30
param(
    [string]$Time = "21:30",
    [string]$TaskName = "Workbench Backup"
)

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $env:USERPROFILE ".workbuddy\binaries\python\versions\3.13.12\python.exe"
if (-not (Test-Path $python)) {
    $python = (Get-Command python -ErrorAction SilentlyContinue).Source
}
if (-not $python -or -not (Test-Path $python)) {
    throw "Python not found. Install Python 3.10+ or edit the python path in this script."
}

$script = Join-Path $root "tools\backup.py"
$action = New-ScheduledTaskAction -Execute $python -Argument ('"{0}" auto' -f $script) -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopOnIdleEnd `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Description "Daily SQLite backup for the workbench (fallback when the server is stopped)." -Force | Out-Null

Write-Host "Registered task: $TaskName (daily at $Time)"
Write-Host "Python: $python"
Write-Host "Test now: Start-ScheduledTask -TaskName `"$TaskName`""
