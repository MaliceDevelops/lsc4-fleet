"""The fleet's modules, for tests that swap its names for stubs by name: swap() sets each on the module that has it, so a
stub is never set where nothing reads it. A module the fleet imports (time, say) is swapped in every part that has it."""
import os, sys, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import common
from lsc4fleet.batches import (checks, claiming, commits, holds, idle_release, near_share, pr_text, pull_requests,
                               releases, rolling_claims)
from lsc4fleet.fleet import fleet, lifecycle, routing

PARTS = [common, lifecycle, holds, routing, checks, commits, near_share, pr_text, releases, pull_requests, claiming,
         rolling_claims, idle_release, fleet]


def holders(name):
    """The parts that have this name: the one that defines it, or each one that imports it (the same object in each,
    a module or, swapped already, its stub)."""
    found = [m for m in PARTS if name in vars(m)]
    assert found, 'no part of the fleet has %s' % name
    assert len({id(vars(m)[name]) for m in found}) == 1, (name, found)
    return found


def keep(*names):
    """What these names are now, for put_back."""
    return {(m, k): getattr(m, k) for k in names for m in holders(k)}


def swap(**names):
    """Sets the names; returns what they were, for put_back."""
    old = {}
    for k, v in names.items():
        for m in holders(k):
            old[m, k] = getattr(m, k)
            setattr(m, k, v)
    return old


def put_back(old):
    for (m, k), v in old.items():
        setattr(m, k, v)


if __name__ == '__main__':   # a name swapped where it lives, and put back
    keep = swap(log=print, time=types.SimpleNamespace(time=lambda: 5))
    assert common.log is print and rolling_claims.time.time() == 5 and common.time.time() == 5
    keep.update({k: v for k, v in swap(time=None).items() if k not in keep})   # twice: the first values are kept
    put_back(keep)
    assert common.log is not print and common.time is rolling_claims.time and hasattr(common.time, 'sleep')
    print('fleetparts ok')
