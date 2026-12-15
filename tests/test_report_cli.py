"""report.py's command line: only a bare `report.py` posts the board; any other argument, --help included, posts nothing."""
import contextlib
import io
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.map import board_payload, map_commands, map_pairing, report


class Cli(unittest.TestCase):
    def run_cli(self, *args):
        posted, picked = [], []
        with patch.object(sys, 'argv', ['report.py', *args]), \
                patch.object(board_payload, 'portal', lambda *a, **k: {}), \
                patch.object(board_payload, 'setup', lambda *a, **k: {}), \
                patch.object(board_payload, 'read_workers', lambda *a, **k: {}), \
                patch.object(board_payload, 'payload', lambda *a, **k: ('{}', None)), \
                patch.object(map_pairing, 'post', lambda body: posted.append(body) or 'ok'), \
                patch.object(map_commands, 'pick', lambda field: picked.append(field) or ''), \
                contextlib.redirect_stdout(io.StringIO()):
            try:
                report.cli()
                code = 0
            except SystemExit as e:
                code = e.code
        return posted, picked, code

    def test_bare_posts_once(self):
        self.assertEqual(self.run_cli()[0], ['{}'])

    def test_any_other_argument_posts_nothing(self):
        for args in (['--help'], ['-h'], ['--selftest'], ['--dry-run'], ['xdk']):
            posted, picked, code = self.run_cli(*args)
            self.assertEqual((posted, picked), ([], []), args)
            self.assertTrue(code, args)   # it exits with a message, not as if it posted

    def test_pick_opens_the_picker_only(self):
        self.assertEqual(self.run_cli('--pick', 'image')[:2], ([], ['image']))


if __name__ == '__main__':
    unittest.main()
