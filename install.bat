@echo off
setlocal
cd /d G:\SCAILStudio
if not exist G:\Wan2GP\venv\Scripts\python.exe (
  echo Existing Wan2GP Python environment was not found.
  exit /b 1
)
G:\Wan2GP\venv\Scripts\python.exe -c "import fastapi,uvicorn; print('FastAPI',fastapi.__version__,'Uvicorn',uvicorn.__version__)"
if errorlevel 1 (
  echo Missing companion runtime dependency. No packages were installed or upgraded.
  exit /b 1
)
G:\Wan2GP\venv\Scripts\python.exe -m py_compile G:\SCAILStudio\pc\server.py
if errorlevel 1 exit /b 1
echo Companion checks passed. Existing Wan2GP environment reused.
exit /b 0
