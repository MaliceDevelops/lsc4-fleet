"""The harness's modules, for tests that stub its names by name: patch() and Names set each on the module that has it, so
a stub is never set where nothing reads it."""
import contextlib, os, sys
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import source_rules
from lsc4fleet.matching import cli_agents, compile_compare, harness, model_calls, row_commit, seeds

PARTS = [harness, source_rules, cli_agents, model_calls, compile_compare, seeds, row_commit]


def owner(name):
    found = [m for m in PARTS if name in vars(m)]
    assert len(found) == 1, (name, found)
    return found[0]


def patch(**names):
    """patch.multiple across the parts, for a with block."""
    stack = contextlib.ExitStack()
    for k, v in names.items():
        stack.enter_context(mock.patch.object(owner(k), k, v))
    return stack


class Names:
    """The parts' names as one dict, as vars(harness) held them all before the split: g['ask'] = f sets model_calls.ask."""
    def __getitem__(g, k):
        return getattr(owner(k), k)

    def __setitem__(g, k, v):
        setattr(owner(k), k, v)

    def update(g, d):
        for k, v in d.items():
            g[k] = v


if __name__ == '__main__':   # each name stubbed where it lives, and put back
    real = model_calls.ask
    with patch(ask=print, STATE_DIR='x'):
        assert model_calls.ask is print and harness.STATE_DIR == 'x'
    assert model_calls.ask is real and harness.STATE_DIR != 'x'
    g = Names()
    keep = {k: g[k] for k in ('ask', 'compile_text')}
    g['ask'], g['compile_text'] = print, len
    assert model_calls.ask is print and compile_compare.compile_text is len
    g.update(keep)
    assert model_calls.ask is real
    print('harnessparts ok')
