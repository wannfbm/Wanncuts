@echo off
setlocal
cd /d "%~dp0"
title WannCuts setup

set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY (
  python --version >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo.
  echo Python was not found on this PC.
  echo Install Python 3.11 or newer from https://www.python.org/downloads/
  echo ^(tick "Add python.exe to PATH" in the installer^), then run install.bat again.
  echo.
  pause
  exit /b 1
)

echo Creating WannCuts's private Python environment...
%PY% -m venv .venv
if errorlevel 1 goto :fail

echo Installing components ^(a few minutes the first time^)...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :fail

echo Installing the subtitles component...
".venv\Scripts\python.exe" -m pip install faster-whisper
if errorlevel 1 echo NOTE: the subtitles component could not be installed. Everything else will work.

echo.
echo Setup finished. Double-click run.bat to start WannCuts.
echo.
if not "%1"=="nopause" pause
exit /b 0

:fail
echo.
echo Setup failed. Copy the messages above and send them to Claude.
echo.
pause
exit /b 1
