@echo off
rem One double-click: makes .venv (once), installs what it needs, signs gh in (once), starts the portal and opens the map's Fleet tab.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Making .venv ...
  py -3 -m venv .venv 2>nul || python -m venv .venv || (echo Install Python 3.12 or newer from python.org, then run this again. & pause & exit /b 1)
)
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check --require-hashes -r requirements.txt || (echo pip could not install requirements.txt & pause & exit /b 1)
rem the map knows you by your GitHub sign-in: sign in once here if gh isn't yet
where gh >nul 2>nul || (echo Install the GitHub CLI first: winget install GitHub.cli  then run this again. & pause & exit /b 1)
gh auth status >nul 2>nul || (echo Sign in to GitHub: & gh auth login --web --git-protocol https --hostname github.com) || (echo gh could not sign in & pause & exit /b 1)
rem the portal makes a new pass each start; this opens this PC's settings page with it (after #), then the map's Fleet tab
echo Opening this PC's settings page and the LSC4 map's Fleet tab.
.venv\Scripts\python.exe -I fleet.py --portal --open
