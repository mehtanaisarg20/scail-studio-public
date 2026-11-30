@echo off
setlocal
cd /d G:\SCAILStudio
set PYTHONUTF8=1
set PYTHONUNBUFFERED=1
set PYTHONNOUSERSITE=1
set "PYTHONPATH=G:\SCAILStudio\pc;G:\SCAILStudio;%PYTHONPATH%"
set TEMP=G:\SCAILStudio\temp
set TMP=G:\SCAILStudio\temp
if not exist "%TEMP%" mkdir "%TEMP%"
set PORT=8765
G:\Wan2GP\venv\Scripts\python.exe -c "import socket,sys; s=socket.socket(); s.bind(('0.0.0.0',8765)); s.close()" >nul 2>nul
if errorlevel 1 set PORT=8766
G:\Wan2GP\venv\Scripts\python.exe -c "import socket,sys; s=socket.socket(); s.bind(('0.0.0.0',int(sys.argv[1]))); s.close()" %PORT% >nul 2>nul
if errorlevel 1 set PORT=8767
echo %PORT%>G:\SCAILStudio\companion-port.txt
echo SCAIL Studio Companion listening on port %PORT% (LAN); Tailscale Serve uses 8443.
echo Pairing token: G:\SCAILStudio\pairing-token.txt
G:\Wan2GP\venv\Scripts\python.exe -m uvicorn pc.server:app --host 0.0.0.0 --port %PORT% --workers 1
set RESULT=%ERRORLEVEL%
echo Companion stopped with exit code %RESULT%.
exit /b %RESULT%
