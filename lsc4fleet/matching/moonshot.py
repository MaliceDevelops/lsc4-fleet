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
