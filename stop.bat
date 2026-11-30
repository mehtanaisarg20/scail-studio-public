@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File G:\SCAILStudio\stop.ps1
exit /b %ERRORLEVEL%
