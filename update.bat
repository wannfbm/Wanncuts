@echo off
rem WannCuts updater: downloads the latest version from GitHub and keeps your
rem settings (config.json), your projects and the installed components.
setlocal
if /i not "%~1"=="--run" (
  rem run a copy from TEMP so this file can be replaced while updating
  copy /y "%~f0" "%TEMP%\wanncuts_update.bat" >nul
  start "WannCuts update" cmd /c ""%TEMP%\wanncuts_update.bat" --run "%~dp0""
  exit /b 0
)
cd /d "%~2"
title WannCuts update
echo.
echo  Updating WannCuts in %CD%
echo.
where git >nul 2>&1
if errorlevel 1 (
  echo  Git is not installed. Install "Git for Windows" from https://git-scm.com/download/win
  echo  then run update.bat again.
  pause
  exit /b 1
)
set /p REPO=<repo_url.txt
if not defined REPO (
  echo  repo_url.txt is missing or empty.
  pause
  exit /b 1
)
rem give WannCuts a moment to close if the update was started from the app
timeout /t 2 /nobreak >nul
if not exist ".git" (
  echo  First update: linking this folder to %REPO%
  git init -q
  git remote add origin "%REPO%"
)
git remote set-url origin "%REPO%"
echo  Downloading the latest version...
git fetch origin main
if errorlevel 1 goto :fail
git reset -q --hard origin/main
if errorlevel 1 goto :fail
git branch -q -M main >nul 2>&1
git branch -q --set-upstream-to=origin/main main >nul 2>&1
if exist ".venv\Scripts\python.exe" (
  echo  Updating components...
  ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
)
for /f %%h in ('git rev-parse --short HEAD') do set "HEAD=%%h"
echo.
echo  WannCuts is up to date (version %HEAD%). Starting it...
echo.
if exist "%CD%\WannCuts.vbs" (start "" wscript "%CD%\WannCuts.vbs") else (start "" "%CD%\run.bat")
exit /b 0

:fail
echo.
echo  The update did not work. If GitHub asked you to log in, log in and run update.bat again.
echo  Your files were not changed.
pause
exit /b 1
