@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"

echo ============================================================
echo   Design Studio Engine - Starting...
echo ============================================================
echo   HTTP Server : http://127.0.0.1:8765
echo   Swagger Docs: http://127.0.0.1:8765/docs
echo   CLI Example : python adapters\cli\dkit.py presets
echo   MCP Server  : python adapters\mcp\mcp_server.py
echo ============================================================
echo.

python -m uvicorn core.server:app --host 127.0.0.1 --port 8765
pause
