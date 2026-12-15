#!/bin/bash
# macOS's stop.bat (on Linux stop.sh runs it): stops the whole fleet program, every agent on this Mac and then its dashboard, as the dashboard's KILL
# FLEET PROGRAM button does. start.command starts it again.
cd "$(dirname "$0")" || exit 1
export LSC4_FIND_PATH="${LSC4_FIND_PATH:-$PATH:/opt/homebrew/bin:/usr/local/bin}"
export PATH="/usr/bin:/bin:/usr/sbin:/sbin"
if [ -x .venv/bin/python ]; then .venv/bin/python -I fleet.py --quit; else echo "The fleet program was never started here: nothing to stop."; fi
read -n 1 -s -r -p "Press any key to close."; echo
