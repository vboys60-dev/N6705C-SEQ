@echo off
rem Double-click launcher for Windows 11. Create .venv and repair a missing package as needed.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    py -3 -m venv .venv || goto :fail
)
".venv\Scripts\python.exe" -c "import n6705c_seq" >nul 2>&1
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -e . || goto :fail
    ".venv\Scripts\python.exe" -c "import n6705c_seq" || goto :fail
)
".venv\Scripts\python.exe" -m n6705c_seq.webgui
if errorlevel 1 goto :fail
exit /b 0
:fail
echo.
echo Failed to start. Needs Python 3.11+ ("py" launcher) and internet on first run.
echo If .venv is broken, delete .venv and retry.
pause
exit /b 1
