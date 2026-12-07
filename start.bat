@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title Workbench
if not defined LCT_PORT set "LCT_PORT=18889"

set "LCT_PYTHON=%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe"
if not exist "%LCT_PYTHON%" set "LCT_PYTHON=python"
"%LCT_PYTHON%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.10 or newer is required.
  pause
  exit /b 1
)

echo.
echo   Workbench
echo   http://localhost:%LCT_PORT%/
echo   Keep this window open while using the workbench.
echo.
"%LCT_PYTHON%" -u server.py
if errorlevel 3 goto :already
if errorlevel 2 goto :portbusy
if errorlevel 1 goto :failed

echo.
echo   Server stopped normally.
pause
exit /b 0

:already
if "%LCT_NO_BROWSER%"=="1" exit /b 3
echo.
echo   [INFO] The workbench is already running on port %LCT_PORT%.
echo   No second instance was started. Opening it in your browser...
start "" "http://localhost:%LCT_PORT%/"
echo   To become the host window: close the other workbench window, then run this file again.
pause
exit /b 0

:portbusy
if "%LCT_NO_BROWSER%"=="1" exit /b 2
echo.
echo   [WARN] Port %LCT_PORT% is occupied by another process.
echo   If the workbench is already open, just use http://localhost:%LCT_PORT%/
start "" "http://localhost:%LCT_PORT%/"
pause
exit /b 0

:failed
echo.
echo   [ERROR] Server exited unexpectedly. Read the message above.
echo   Common cause: port %LCT_PORT% occupied, or Python missing permissions.
pause
exit /b 1
