@echo off
rem Runs one SciVigilance site refresh. n8n SciVigil Control calls this twice a day (5:15 AM and 6 PM PT).
rem install_task.ps1 writes the Python to use into work\python.txt (a regular build, not the free-threaded 3.14t).
cd /d "%~dp0\..\.."
set PYTHONUTF8=1
set "PYEXE="
if exist work\python.txt set /p PYEXE=<work\python.txt
if defined PYEXE if exist "%PYEXE%" ("%PYEXE%" -X utf8 scripts\run_refresh.py %* & goto :eof)
where py >nul 2>nul && (py -3 -X utf8 scripts\run_refresh.py %*) || (python -X utf8 scripts\run_refresh.py %*)
