@echo off
rem Double-click this, or run it in a terminal. What it does and its options are in install.ps1.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set "STATUS=%ERRORLEVEL%"
rem Leave a double-clicked window open, so what it says can be read.
if "%~1"=="" pause
exit /b %STATUS%
