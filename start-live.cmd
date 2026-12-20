@echo off
setlocal
cd /d "%~dp0"
if exist "python\pythonw.exe" (
  start "" "python\pythonw.exe" -E -s -B -X utf8 "%~dp0run_demo.py" --live %*
  exit /b 0
)
if not exist ".venv\Scripts\pythonw.exe" (
  echo Please run setup.cmd first. Python 3.14 x64 and WebView2 required.
  if not defined AGENT_BENCH_BATCH pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -B -X utf8 "%~dp0run_demo.py" --live %*
