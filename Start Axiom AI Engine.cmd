@echo off
rem Starts Axiom AI Engine in its own window, using the copy installed in .venv.
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo First run: run setup.cmd once to install the app.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m axiom_ai_engine
