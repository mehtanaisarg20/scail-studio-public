@echo off
setlocal
cd /d G:\SCAILStudio
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1
set PYTHONNOUSERSITE=1
set SCAIL_STUDIO_PORT=8766
set TEMP=G:\SCAILStudio\temp
set TMP=G:\SCAILStudio\temp
if not exist "%TEMP%" mkdir "%TEMP%"
G:\Wan2GP\venv\Scripts\python.exe G:\SCAILStudio\pc\run.py
set RESULT=%ERRORLEVEL%
echo Companion stopped with exit code %RESULT%.
exit /b %RESULT%
