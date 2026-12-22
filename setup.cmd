@echo off
rem One-time install: makes a private Python environment in .venv and installs the app.
cd /d "%~dp0"
where py >nul 2>nul || (echo Install Python 3.12 or newer from python.org first, then run this again. & pause & exit /b 1)
py -3 -m venv .venv || (pause & exit /b 1)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -e ".[window,assist]" || (pause & exit /b 1)
echo.
echo Installed. Double-click "Start Axiom AI Engine.cmd" to open the app.
pause
