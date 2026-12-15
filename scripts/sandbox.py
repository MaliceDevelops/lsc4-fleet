"""Runs Docker compiles side by side with local ones (--compare).

The code is lsc4fleet/matching/sandbox.py. This file stays here so start.cmd, the commands in the docs and the
portal's process checks keep working."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the app's folder (-I leaves it off)
from lsc4fleet.matching import sandbox

if __name__ == '__main__':
    sandbox.cli()
else:   # an older `import sandbox` gets the package's module, never a second copy
    sys.modules[__name__] = sandbox
