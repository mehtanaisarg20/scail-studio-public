@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%ROOT%pc\run_companion.ps1"
exit /b %ERRORLEVEL%
