@echo off
rem Double-click this, or run it in a terminal. What it does and its options are in start.ps1.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
set "STATUS=%ERRORLEVEL%"
rem Leave the window open when something went wrong, so the reason can be read.
if not "%STATUS%"=="0" pause
exit /b %STATUS%
