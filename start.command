#!/bin/bash
# macOS's start.cmd: double-click it in Finder (it opens in Terminal); on Linux start.sh runs it. Makes .venv (once),
# installs what it needs, signs gh in (once), starts the portal and prints the links to its pages and the map's Fleet tab.
cd "$(dirname "$0")" || exit 1
fail() { echo "$1"; read -n 1 -s -r -p "Press any key to close."; echo; exit 1; }

# Your PATH is kept apart, only for config.py to find a program the first time; from here on a program is taken only
# from the system's own folders (config.py adds the folders of the programs you OK'd for what it starts).
export LSC4_FIND_PATH="${LSC4_FIND_PATH:-$PATH:/opt/homebrew/bin:/usr/local/bin}"

if [ ! -x .venv/bin/python ]; then
  echo "Making .venv ..."
  PY=""
  for c in python3.13 python3 python3.14 python3.12; do
    p="$(PATH="$LSC4_FIND_PATH" command -v "$c")" || continue
    "$p" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null && { PY="$p"; break; }
  done
  [ -n "$PY" ] || fail "Install Python 3.12 or newer (python.org, brew install python, or Linux's python3 and python3-venv packages), then run this again."
  "$PY" -m venv .venv || fail "Could not make .venv (on Debian or Ubuntu: sudo apt install python3-venv)"
fi
export PATH="/usr/bin:/bin:/usr/sbin:/sbin"

# pip reads no config file and no PIP_ variable, and takes wheels only, from PyPI, each checked by its hash in requirements.txt
for v in $(env | sed -n 's/^\(PIP_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
export PIP_CONFIG_FILE=/dev/null
.venv/bin/python -m pip install -q --isolated --disable-pip-version-check --only-binary :all: \
  --index-url https://pypi.org/simple --require-hashes -r requirements.txt || fail "pip could not install requirements.txt"

# the map knows you by your GitHub sign-in: sign in once here if gh isn't yet (gh as config.py finds and checks it)
# (2: gh changed, or wasn't there at your last OK: the settings page's OK is the fix, so it opens all the same)
.venv/bin/python -I scripts/config.py --gh-login
rc=$?
if [ $rc -eq 1 ]; then fail ""; elif [ $rc -eq 2 ]; then read -n 1 -s -r -p "Press any key to go on."; echo; fi

# the portal's pages are TypeScript, built to portal/js with Node.js when they changed (a stale build isn't served)
.venv/bin/python -I scripts/config.py --build-portal || fail ""

# no browser opens by itself. This prints the links to this Mac's pages (with the portal's pass after #) and the map's
# Fleet tab, then stays: a feed of what the program does. Ctrl+C or closing this window stops every agent and the
# portal, as the Settings page's KILL FLEET PROGRAM button and stop.command do.
.venv/bin/python -I fleet.py --portal --open || fail ""
