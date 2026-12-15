"""Posts this portal's board to the map; --pick opens a file picker.

The code is lsc4fleet/map/report.py; this script is how start.cmd, the docs and the portal run it."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the app's folder (-I leaves it off)
from lsc4fleet.map import report

if __name__ == '__main__':
    report.cli()
else:   # an older `import report` gets the package's module, never a second copy
    sys.modules[__name__] = report
