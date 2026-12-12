@echo off
setlocal
set "ROOT=%~dp0..\"
call "%ROOT%run.bat"
exit /b %ERRORLEVEL%
