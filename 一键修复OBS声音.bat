@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0fix_obs_audio.ps1" %*
if errorlevel 1 (
  echo.
  echo Something went wrong. Try right-click -^> Run as administrator.
  timeout /t 8 >nul
)