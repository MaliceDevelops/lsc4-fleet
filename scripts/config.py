"""Checks this setup, signs in to GitHub (--gh-login) and clones the repos (--setup).

The code is lsc4fleet/core/config.py; this script is how start.cmd, the docs and the portal run it."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the app's folder (-I leaves it off)
from lsc4fleet.core import config

if __name__ == '__main__':
    config.cli()
else:   # an older `import config` gets the package's module, never a second copy
    sys.modules[__name__] = config
