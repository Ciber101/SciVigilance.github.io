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

# Pick a regular (not free-threaded "3.14t") Python: Pillow's wheels don't load in the free-threaded build.
$probe = "import sys,sysconfig; print(sys.executable if not sysconfig.get_config_var('Py_GIL_DISABLED') else '')"
$pyExe = $null
foreach ($c in @(@('py','-3.14'), @('py','-3.13'), @('py','-3.12'), @('py','-3'), @('python'))) {
  if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
  $args2 = @($c | Select-Object -Skip 1) + @('-c', $probe)
  $out = (& $c[0] @args2 2>$null | Select-Object -Last 1)
  if ($LASTEXITCODE -eq 0 -and $out -and (Test-Path $out)) { $pyExe = $out.Trim(); break }
}
if (-not $pyExe) { throw 'No regular (non free-threaded) Python 3 found. Install Python 3.13 or 3.14 from python.org.' }
Write-Host "Python: $pyExe"
& $pyExe -m pip install --user --quiet -r (Join-Path $repo 'requirements.txt')

# Remember where Python and Claude live, because Task Scheduler runs with a thinner PATH than your terminal.
$work = Join-Path $repo 'work'; New-Item -ItemType Directory -Force -Path $work | Out-Null
Set-Content -Path (Join-Path $work 'python.txt') -Value $pyExe -Encoding ascii
# Prefer a real claude.exe: Python can't start the claude.ps1 shim that Get-Command often finds first.
$cands = @(Join-Path $env:USERPROFILE '.local\bin\claude.exe') +
         @(Get-Command claude -All -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object Source) +
         @(Join-Path $env:APPDATA 'npm\claude.cmd')
$claudePath = $cands | Where-Object { $_ -and $_ -match '\.(exe|cmd|bat)$' -and (Test-Path $_) } |
              Sort-Object { if ($_ -like '*.exe') { 0 } else { 1 } } | Select-Object -First 1
if ($claudePath) {
  Set-Content -Path (Join-Path $work 'claude.txt') -Value $claudePath -Encoding ascii
  Write-Host "Claude: $claudePath"
} else { Write-Warning 'No claude.exe or claude.cmd found; the writer will fall back to Ollama.' }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Write-Warning 'git is not on PATH; the refresh needs it.' }

$action  = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c `"$cmd`"" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddHours(1).AddMinutes(7) `
             -RepetitionInterval (New-TimeSpan -Hours 3) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -AllowStartIfOnBatteries `
             -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'SciVigil Site Refresh' -Action $action -Trigger $trigger -Settings $settings `
  -Description 'SciVigilance site refresh every 3 hours (scripts\run_refresh.py). Logs in logs\.' -Force | Out-Null
Write-Host 'Task "SciVigil Site Refresh" is set: every 3 hours at :07 past 1, 4, 7, 10, 13, 16, 19 and 22.'

if ($RunNow) { Start-ScheduledTask -TaskName 'SciVigil Site Refresh'; Write-Host 'Started a run now. Watch logs\refresh-*.log' }
