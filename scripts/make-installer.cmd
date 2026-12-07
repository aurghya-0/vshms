@echo off
rem Double-click to make the VSHMS installer for hospitals (dist\installer\VSHMS-Setup-*.exe).
rem Options are passed on, e.g.  make-installer.cmd -Check   (see scripts\make-installer.ps1).
rem The window stays open at the end so you can read where the installer is, or what went wrong.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0make-installer.ps1" %*
if errorlevel 1 (
  echo.
  echo The installer was not made. Read the message above.
) else (
  echo.
  echo The installer is in the dist\installer folder.
)
pause
