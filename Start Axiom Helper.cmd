@echo off
rem Run this on the OTHER computer: it lets the assistant on your main computer use this one.
rem Usage: "Start Axiom Helper.cmd" --listen THIS-ADDRESS --only MAIN-COMPUTER-ADDRESS
rem Closing the window turns it off.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo First run: run setup.cmd once to install the app.
  pause
  exit /b 1
)
title Axiom helper
".venv\Scripts\python.exe" -m axiom_ai_engine.helper %*
pause
