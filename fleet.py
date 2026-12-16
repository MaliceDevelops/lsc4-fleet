"""Starts the fleet (--up, --stop, --status, --portal ...).

The code is lsc4fleet/fleet/fleet.py and the rest of lsc4fleet/ (docs/CONTRIBUTING.md says which does what). This file
stays here so start.cmd, the commands in the docs and the portal's process checks keep working."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # -I leaves this folder off the path
if __name__ == '__main__' and sys.argv[1:2] == ['--dots']:
    # The local monitor has no reason to import runner state or legacy portal configuration.
    from lsc4fleet.dots.app import cli as dots_cli
    raise SystemExit(dots_cli(sys.argv[2:]))
from lsc4fleet.fleet import fleet

if __name__ == '__main__':
    fleet.cli()
else:   # an older `import fleet` gets the package's module, never a second copy
    sys.modules[__name__] = fleet
