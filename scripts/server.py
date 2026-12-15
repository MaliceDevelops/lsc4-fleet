"""The portal: python -I scripts/server.py [--port 8787] serves http://127.0.0.1:8787 (settings: /settings.html).

The code is lsc4fleet/portal/server.py; the pages it serves are in portal/. `fleet.py --portal` starts it."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the app's folder (-I leaves it off)
from lsc4fleet.portal import server

if __name__ == '__main__':
    server.main()
else:   # an older `import server` gets the package's module, never a second copy
    sys.modules[__name__] = server
