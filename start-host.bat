@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title Workbench - Host Mode
set LCT_HOST_MODE=1
if not defined LCT_PORT set "LCT_PORT=18889"

set "LCT_PYTHON=%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe"
if not exist "%LCT_PYTHON%" set "LCT_PYTHON=python"

echo.
echo   Workbench - host mode (login required)
echo   First run: set LCT_ADMIN_PASSWORD, or run tools\host_admin.py create-admin admin
echo   URL: http://127.0.0.1:%LCT_PORT%/
echo.
"%LCT_PYTHON%" -u server.py
pause
