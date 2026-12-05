@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem ---------------------------------------------------------------
rem  Genesis CAM MCP over Streamable HTTP (needed because DSH's
rem  sandboxed stdio child cannot read the High integrity get.exe).
rem  Double-click this file and accept the UAC prompt.
rem  Keep the window open while you use the MCP tools.
rem ---------------------------------------------------------------

net session >nul 2>&1
if errorlevel 1 (
  echo 正在请求管理员权限 / requesting administrator rights...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

set "GENESIS_MCP_CONFIG=%~dp0workspace\config.json"
set "GENESIS_MCP_HTTP_HOST=127.0.0.1"
set "GENESIS_MCP_HTTP_PORT=8765"
title Genesis CAM MCP (HTTP) 127.0.0.1:8765

echo ============================================================
echo  Genesis CAM MCP server  (Streamable HTTP)
echo  URL    : http://127.0.0.1:8765/mcp
echo  Config : %GENESIS_MCP_CONFIG%
echo  关闭此窗口 = 停止 MCP 服务
echo ============================================================
echo.

"%~dp0.venv\Scripts\python.exe" "%~dp0serve_http.py"
set EXITCODE=%errorlevel%

echo.
if not "%EXITCODE%"=="0" (
  echo [失败] exit code %EXITCODE%
  echo 端口被占用时：先关闭占用 8765 的程序，或设置 GENESIS_MCP_HTTP_PORT 换端口
  echo 并同步修改 DSH 的 cordis.patch.yml 里的 url。
) else (
  echo 服务已停止。
)
pause
