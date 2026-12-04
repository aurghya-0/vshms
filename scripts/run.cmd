@echo off
rem Double-click to start VSHMS. The window stays open while the app runs; close it or press Ctrl+C to stop.
rem The window also stays open if something goes wrong, so you can read the message.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1" %*
if errorlevel 1 (
  echo.
  echo VSHMS did not start. Read the message above, or see docs\SETUP.md.
  pause
)
