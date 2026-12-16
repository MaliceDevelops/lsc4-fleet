@echo off
rem One double-click: makes .venv (once), installs what it needs, signs gh in (once), starts the portal and prints the links
rem to its pages and the map's Fleet tab; then this window is the fleet program's (Ctrl+C or closing it stops it all).
cd /d "%~dp0"
rem never run a program named without a folder from the working folder, and from here on take one only from Windows' own
rem folders: a folder early on your PATH may be one another account on this PC can swap. Your PATH is kept apart, only for
rem config.py to find a program the first time; what it starts gets the folders of the programs you OK'd as well.
set NoDefaultCurrentDirectoryInExePath=1
if not defined LSC4_FIND_PATH set "LSC4_FIND_PATH=%PATH%"
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem;%SystemRoot%\System32\WindowsPowerShell\v1.0"
set "PYL=%SystemRoot%\py.exe"
title LSC4 Fleet
if not exist "%PYL%" set "PYL=%LOCALAPPDATA%\Programs\Python\Launcher\py.exe"
if not exist .venv\Scripts\python.exe (
  echo Making .venv ...
  "%PYL%" -3 -m venv .venv 2>nul || (echo Install Python 3.12 or newer from python.org, with its py launcher, then run this again. & pause & exit /b 1)
)
rem pip reads no config file (not even C:\ProgramData\pip\pip.ini or .venv's own: --isolated alone still reads those) and
rem no PIP_ variable, and takes wheels only, from PyPI, each checked by its hash in requirements.txt
set PIP_CONFIG_FILE=nul
.venv\Scripts\python.exe -m pip install -q --isolated --disable-pip-version-check --only-binary :all: --index-url https://pypi.org/simple --require-hashes -r requirements.txt || (echo pip could not install requirements.txt & pause & exit /b 1)
rem the map knows you by your GitHub sign-in: sign in once here if gh isn't yet (gh as config.py finds and checks it)
rem (2: gh changed, or wasn't there at your last OK: the settings page's OK is the fix, so it opens all the same)
.venv\Scripts\python.exe -I scripts\config.py --gh-login
if errorlevel 2 (pause) else if errorlevel 1 (pause & exit /b 1)
rem the portal's pages are TypeScript, built to portal\js with Node.js when they changed (a stale build isn't served)
.venv\Scripts\python.exe -I scripts\config.py --build-portal || (pause & exit /b 1)
rem no browser opens by itself. This prints the links to this PC's pages (with the portal's pass after #) and the map's
rem Fleet tab, then stays: a feed of what the program does. Ctrl+C or closing this window stops every agent and the
rem portal, as the Settings page's KILL FLEET PROGRAM button and stop.bat do.
.venv\Scripts\python.exe -I fleet.py --portal --open
