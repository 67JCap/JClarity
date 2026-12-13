@echo off
rem Prints a ready-to-paste MCP client configuration (Claude Desktop / Cursor / Cline ...) for THIS installation.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Run install_windows.bat first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m jclarity.mcp_server --print-config
echo.
echo Paste the JSON above into your MCP client config (Claude Desktop: %%APPDATA%%\Claude\claude_desktop_config.json).
pause
