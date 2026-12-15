"""Matches rows by hand (--rows, --worker ...).

The code is lsc4fleet/matching/harness.py. This file stays here so start.cmd, the commands in the docs and the
portal's process checks keep working."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the app's folder (-I leaves it off)
from lsc4fleet.matching import harness

if __name__ == '__main__':
    harness.cli()
else:   # an older `import harness` gets the package's module, never a second copy
    sys.modules[__name__] = harness
