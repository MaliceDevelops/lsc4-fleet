#!/bin/bash
# tools/match.py inside the sandbox container (sandbox.py). /repo, /in and the image are read-only.
[ -f /work/stage1/XDK/bin/win32/cl.exe ] || { echo "XDK not extracted yet: run the sandbox's run.ps1 once first"; exit 2; }
sed 's/include\\win32/include\\win32;Z:\\repo\\src/' /opt/xdk/xbox-cl > /tmp/xbox-cl && chmod +x /tmp/xbox-cl
export XBOX_CL=/tmp/xbox-cl GTA4_IMAGE=/game/image.bin PYTHONDONTWRITEBYTECODE=1
wineboot -i >/dev/null 2>&1                  # make the Wine prefix once, not inside the first compile
cd /repo
timeout 3600 python3 tools/match.py "$@"; rc=$?
wineserver -k 2>/dev/null
exit $rc
