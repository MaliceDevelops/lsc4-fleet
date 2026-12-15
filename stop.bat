@echo off
rem billy 12-15: stops the whole fleet program, every agent on this PC and then its dashboard, as the dashboard's KILL FLEET
rem PROGRAM button does. start.cmd starts it again.
title LSC4 Fleet: stop
cd /d "%~dp0"
rem programs only from Windows' own folders, as start.cmd takes them (see there)
set NoDefaultCurrentDirectoryInExePath=1
if not defined LSC4_FIND_PATH set "LSC4_FIND_PATH=%PATH%"
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem;%SystemRoot%\System32\WindowsPowerShell\v1.0"
if not exist .venv\Scripts\python.exe (echo The fleet program was never started here: nothing to stop. & pause & exit /b 0)
.venv\Scripts\python.exe -I fleet.py --quit
pause
