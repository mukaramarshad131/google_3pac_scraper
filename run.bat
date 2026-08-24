@echo off
cd /d "%~dp0"
echo Clearing stale Google 3PAC scraper servers on port 5000...
".venv\Scripts\python.exe" scripts\kill_stale_server.py 2>nul
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" app.py
) else (
  echo Creating virtual environment...
  python -m venv .venv
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  ".venv\Scripts\python.exe" -m playwright install chromium
  ".venv\Scripts\python.exe" app.py
)
