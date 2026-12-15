"""Runs Docker compiles side by side with local ones (--compare).

The code is lsc4fleet/matching/sandbox.py; this script is how start.cmd, the docs and the portal run it."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the app's folder (-I leaves it off)
from lsc4fleet.matching import sandbox

if __name__ == '__main__':
    sandbox.cli()
else:   # an older `import sandbox` gets the package's module, never a second copy
    sys.modules[__name__] = sandbox
