@echo off
setlocal
title JClarity - Windows Installer
echo ============================================
echo   JClarity: Windows Installer
echo ============================================
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_windows.ps1"
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [ERROR] Installation failed with code %ERRORLEVEL%.
    pause
    exit /b %ERRORLEVEL%
)
echo.
echo [DONE] Use run_windows.bat to start JClarity.
pause
