"""Local read-only helper-note lookup for Fleet and interactive agents."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.matching import helper_notes


if __name__ == '__main__':
    raise SystemExit(helper_notes.main())
