"""A worker asks no model while no compile can run (fleet.compile_held), and starts at most one full check of main to
move a stale clone.   python -I tests/test_compile_held.py"""
import os, sys, threading, time, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.fleet import fleet


class CompileHeld(unittest.TestCase):
    def setUp(t):
        fleet.KICKED[0] = 0.0
        t.checked = []
        for p in (patch.object(fleet.holds, 'fetch_main', lambda: None),
                  patch.object(fleet.common, 'git', lambda *a: 'abc\n'),
                  patch.object(fleet.checks, 'full_check', t.checked.append),
                  patch.object(fleet.pinning, 'compiler_changed', lambda: ''),
                  patch.object(fleet.common, 'CPP_CLONE', 'clone')):
            p.start(); t.addCleanup(p.stop)

    def wait(t):
        for th in threading.enumerate():
            if th is not threading.current_thread() and th.daemon:
                th.join(2)

    def test_held_waits_and_checks_main_once(t):
        with patch.object(fleet.tools_hold, 'flags_held', lambda wt: 'flags not OK'):
            t.assertEqual(fleet.compile_held(), 'flags not OK')
            t.assertEqual(fleet.compile_held(), 'flags not OK')   # a second worker: no second check
            t.wait()
        t.assertEqual(t.checked, ['abc'])

    def test_compiler_changed_holds_too(t):
        with patch.object(fleet.tools_hold, 'flags_held', lambda wt: ''), \
             patch.object(fleet.pinning, 'compiler_changed', lambda: 'cl changed'):
            t.assertEqual(fleet.compile_held(), 'cl changed')

    def test_file_being_replaced_holds_once(t):
        calls = []
        def flaky(wt):   # matches.csv mid-replace on Windows: PermissionError once, then readable
            calls.append(wt)
            if len(calls) == 1:
                raise PermissionError(13, 'being replaced')
            return ''
        with patch.object(fleet.tools_hold, 'flags_held', flaky):
            t.assertEqual(fleet.compile_held(), 'a file it reads is being replaced')   # the worker lives on
            t.assertEqual(fleet.compile_held(), '')
        t.assertEqual(t.checked, [])   # no full check for a file mid-replace

    def test_no_clone_not_held(t):
        with patch.object(fleet.common, 'CPP_CLONE', None):
            t.assertEqual(fleet.compile_held(), '')

    def test_not_held(t):
        with patch.object(fleet.tools_hold, 'flags_held', lambda wt: ''):
            t.assertEqual(fleet.compile_held(), '')
        t.assertEqual(t.checked, [])


if __name__ == '__main__':
    unittest.main()
