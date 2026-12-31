@echo off
setlocal
echo Checking data\raw_salaries\ for new DK/FD NFL CSVs and triggering GitHub Actions...
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0push_raw_salaries.ps1"
echo.
pause
