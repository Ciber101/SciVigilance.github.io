# One-time setup for the SciVigilance site refresh on Windows.
# Run in PowerShell from anywhere:  powershell -ExecutionPolicy Bypass -File <repo>\scripts\windows\install_task.ps1
# What it does: installs the 3 Python packages, then creates a Task Scheduler job "SciVigil Site Refresh"
# that runs scripts\windows\run_refresh.cmd every 3 hours (1:07, 4:07, 7:07 ... 22:07), only while you're signed in,
# and catches up after the PC was asleep. Remove it any time with:  Unregister-ScheduledTask -TaskName "SciVigil Site Refresh"
param([switch]$RunNow)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$cmd  = Join-Path $repo 'scripts\windows\run_refresh.cmd'
Write-Host "Repo: $repo"

$py = if (Get-Command py -ErrorAction SilentlyContinue) { 'py' } else { 'python' }
& $py -m pip install --user -r (Join-Path $repo 'requirements.txt')

foreach ($tool in 'git', 'claude') {
  if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { Write-Warning "$tool is not on PATH; the refresh needs it." }
}

$action  = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$cmd`"" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddHours(1).AddMinutes(7) `
             -RepetitionInterval (New-TimeSpan -Hours 3) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -AllowStartIfOnBatteries `
             -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'SciVigil Site Refresh' -Action $action -Trigger $trigger -Settings $settings `
  -Description 'SciVigilance site refresh every 3 hours (scripts\run_refresh.py). Logs in logs\.' -Force | Out-Null
Write-Host 'Task "SciVigil Site Refresh" is set: every 3 hours at :07 past 1, 4, 7, 10, 13, 16, 19 and 22.'

if ($RunNow) { Start-ScheduledTask -TaskName 'SciVigil Site Refresh'; Write-Host 'Started a run now. Watch logs\refresh-*.log' }
