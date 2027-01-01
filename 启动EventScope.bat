@echo off
cd /d "%~dp0" || exit /b 1
where py >nul 2>nul
if errorlevel 1 (
  python -B -S -X utf8 run.py %*
) else (
  py -3 -B -S -X utf8 run.py %*
)
if errorlevel 1 pause
