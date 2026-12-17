@echo off
setlocal
rem Local source launcher, no installation or change to the existing MCP service.
set "PYTHONPATH=%~dp0.venv\Lib\site-packages"
set "PYTHONNOUSERSITE=1"
py -3.12 -B -X utf8 "%~dp0run_mcp.py"
exit /b %errorlevel%
