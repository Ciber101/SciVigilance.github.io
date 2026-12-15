@echo off
rem Runs one SciVigilance site refresh. Task Scheduler calls this every 3 hours.
cd /d "%~dp0\..\.."
set PYTHONUTF8=1
where py >nul 2>nul && (py -3 -X utf8 scripts\run_refresh.py %*) || (python -X utf8 scripts\run_refresh.py %*)
