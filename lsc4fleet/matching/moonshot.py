"""Branch defaults scoped to one matching row, never exported to child processes."""
from contextlib import contextmanager
from contextvars import ContextVar
import os
import subprocess

from lsc4fleet.core import config

_active = ContextVar('moonshot_active', default=False)


def on_branch():
    if not os.path.exists(os.path.join(config.HERE, '.git')):
        return False
    try:
        return config.git('branch', '--show-current', cwd=config.HERE, timeout=5).strip() == 'moonshot'
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return False


@contextmanager
def row(info):
    token = _active.set(info.get('moonshot') is True and on_branch())
    try:
        yield
    finally:
        _active.reset(token)


def enabled(name):
    return os.environ.get(name, '1' if _active.get() else '0') == '1'


def trial(info, addr, size):
    """Stable address groups for explicitly enrolled agents. Group 0 uses branch defaults."""
    if not (_active.get() and info.get('moonshot_trial') is True and int(size) >= 2048):
        return info
    group = (int(addr, 16) // 4) % 5
    options = dict(info, trial_group=group)
    if group == 1:
        options['regional_assembly'] = True
    elif group == 2:
        options['edit_protocol'] = True
    elif group == 3:
        options['structural_challengers'] = True
    elif group == 4 and info.get('adaptive_budget') is None:
        options['adaptive_budget'] = 8
    return options
