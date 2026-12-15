"""Says who holds each row left (the portal runs it).

The code is lsc4fleet/batches/holders.py; this script is how start.cmd, the docs and the portal run it."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the app's folder (-I leaves it off)
from lsc4fleet.batches import holders

if __name__ == '__main__':
    holders.cli()
else:   # an older `import holders` gets the package's module, never a second copy
    sys.modules[__name__] = holders
