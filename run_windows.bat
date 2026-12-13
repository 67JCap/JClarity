@echo off
setlocal
title JClarity - Server (Hot Reload ON)
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Virtual environment .venv not found. Run install_windows.bat first.
    pause
    exit /b 1
)

rem Local tools installed by install_windows.bat (found automatically too, PATH just speeds it up)
if exist ".tools\slang\bin" set "PATH=%~dp0.tools\slang\bin;%PATH%"

echo Starting JClarity (hot reload ON) - http://127.0.0.1:8420  [Ctrl+C to stop]
".venv\Scripts\python.exe" run.py --open %*
if %ERRORLEVEL% NEQ 0 pause
