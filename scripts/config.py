"""Checks this setup, signs in to GitHub (--gh-login) and clones the repos (--setup).

The code is lsc4fleet/core/config.py. This file stays here so start.cmd, the commands in the docs and the
portal's process checks keep working."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the app's folder (-I leaves it off)
from lsc4fleet.core import config

if __name__ == '__main__':
    config.cli()
else:   # an older `import config` gets the package's module, never a second copy
    sys.modules[__name__] = config
