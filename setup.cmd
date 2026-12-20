@echo off
setlocal
cd /d "%~dp0"
set "PYTHONNOUSERSITE=1"
if exist "python\python.exe" (
  "python\python.exe" -E -s -B -X utf8 run_demo.py --installed --smoke || goto fail
  echo Ready ^(bundled Python 3.14 x64^). Run start-demo.cmd or start-live.cmd
  exit /b 0
)
set "PIP_CONFIG_FILE=NUL"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
set "BASE=py -3.14"
where py >nul 2>&1 || set "BASE=python"
%BASE% -I -c "import sys,struct;sys.exit(0 if sys.version_info[:2]==(3,14) and struct.calcsize('P')==8 else 1)" || goto fail
if not exist ".venv\Scripts\python.exe" %BASE% -I -m venv .venv
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -I -c "import sys,struct;sys.exit(0 if sys.version_info[:2]==(3,14) and sys.prefix!=sys.base_prefix and struct.calcsize('P')==8 else 1)" || goto fail
".venv\Scripts\python.exe" -I -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt || goto fail
".venv\Scripts\python.exe" -I -m pip check || goto fail
".venv\Scripts\python.exe" -B -X utf8 run_demo.py --smoke || goto fail
echo Ready. Run the Agent Bench desktop shortcut (or start-demo.cmd for offline demo).
exit /b 0
:fail
echo Setup failed. Check Python 3.14 x64, WebView2, network and the error above.
if not defined AGENT_BENCH_BATCH pause
exit /b 1
