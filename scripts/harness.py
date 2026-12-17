"""Matches rows by hand (--rows, --worker ...).

The code is lsc4fleet/matching/harness.py; this script is how start.cmd, the docs and the portal run it."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the app's folder (-I leaves it off)
if __name__ == '__main__' and sys.argv[1:2] == ['--block-diff']:
    from lsc4fleet.matching import block_diff
    raise SystemExit(block_diff.main(sys.argv[2:]))

from lsc4fleet.matching import harness

if __name__ == '__main__':
    harness.cli()
else:   # an older `import harness` gets the package's module, never a second copy
    sys.modules[__name__] = harness
