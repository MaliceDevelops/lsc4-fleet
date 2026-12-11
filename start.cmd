@echo off
rem One double-click: makes .venv (once), installs what it needs, starts the portal and opens the settings page.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Making .venv ...
  py -3 -m venv .venv 2>nul || python -m venv .venv || (echo Install Python 3.12 or newer from python.org, then run this again. & pause & exit /b 1)
)
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt || (echo pip could not install requirements.txt & pause & exit /b 1)
.venv\Scripts\python.exe -I fleet.py --portal --open
