"""The map's "update" command and the version on the board (map_commands, board_payload, portal/updater.py)."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.map import board_payload, map_commands
from lsc4fleet.portal import updater

OLD, NEW = 'a' * 40, 'b' * 40
BEHIND = {'channel': 'stable', 'current': OLD, 'tag': 'v1.0.0', 'newest': {'sha': NEW, 'tag': 'v1.1.0', 'date': ''}}
FRESH = {'channel': 'stable', 'current': NEW, 'tag': 'v1.1.0', 'newest': {'sha': NEW, 'tag': 'v1.1.0', 'date': ''}}
NO_RELEASE = {'channel': 'stable', 'current': OLD, 'tag': None, 'note': updater.NO_RELEASE}


class Portal:
    """This PC's portal as map_commands calls it: /api/update?cached=1 answers `check`, the update job's log goes as
    `logs` says, one answer per read."""
    def __init__(self, check, logs=()):
        self.check, self.logs, self.posted = check, list(logs), []

    def __call__(self, path, body=None):
        if body is not None:
            self.posted.append(path)
            return {'output': 'updating'}
        if path == '/api/update?cached=1':
            return self.check
        if not self.posted:   # run()'s own read of the settings, before it starts the update
            return {'settings': {'agents': []}, 'jobs': {}}
        log, running = self.logs.pop(0) if self.logs else ([], False)
        return {'settings': {'agents': []}, 'jobs': {'update': {'running': running, 'log': log}}}


class Version(unittest.TestCase):
    def test_board_version(self):
        self.assertEqual(board_payload.version(BEHIND),
                         {'channel': 'stable', 'current': 'v1.0.0', 'newest': 'v1.1.0', 'available': True, 'note': ''})
        self.assertFalse(board_payload.version(FRESH)['available'])
        zip_copy = board_payload.version(dict(BEHIND, current=None, tag=None))
        self.assertEqual((zip_copy['current'], zip_copy['available']), ('unknown', True))   # unknown still offers it
        none = board_payload.version(NO_RELEASE)
        self.assertEqual((none['newest'], none['available'], none['note']), (None, False, updater.NO_RELEASE))

    def test_check_kept_ten_minutes(self):
        now, asked = [1000.0], []
        with patch.dict(updater.CACHE, clear=True), patch.object(updater.time, 'time', lambda: now[0]), \
             patch.object(updater, 'channel', return_value='stable'), \
             patch.object(updater, 'ask', side_effect=lambda: asked.append(1) or dict(BEHIND)):
            updater.cached()
            now[0] += 599
            updater.cached()
            self.assertEqual(len(asked), 1)   # within 10 minutes: no more GitHub calls
            now[0] += 2
            updater.cached()
            self.assertEqual(len(asked), 2)
            updater.check()   # the Settings card's own check refreshes it too
            self.assertEqual(len(asked), 3)
            with patch.object(updater, 'channel', return_value='beta'):
                updater.cached()   # a new channel is asked at once
            self.assertEqual(len(asked), 4)


class Command(unittest.TestCase):
    def run_update(self, portal):
        with patch.object(board_payload, 'portal', portal), patch.object(map_commands.time, 'sleep', lambda s: None), \
             patch.object(map_commands.os.path, 'exists', return_value=False):   # (no state/map.dryrun)
            out = map_commands.run('update', {})
            return out() if callable(out) else out

    def test_up_to_date_or_no_release_runs_nothing(self):
        for check, says in ((FRESH, 'your PC runs v1.1.0'), (NO_RELEASE, 'No release yet')):
            with self.subTest(says):
                portal = Portal(check)
                self.assertIn(says, self.run_update(portal))
                self.assertEqual(portal.posted, [])

    def test_update_answers_what_happened(self):
        portal = Portal(BEHIND, [(['downloading release v1.1.0'], True),
                                 (['downloading release v1.1.0', 'replaced 12 files', 'updated to v1.1.0',
                                   'restarting the app and the workers'], True)])
        out = self.run_update(portal)
        self.assertEqual(portal.posted, ['/api/update'])
        self.assertTrue(out.startswith('updated your PC to v1.1.0 (downloading release v1.1.0; replaced 12 files'), out)

    def test_failed_update_says_why(self):
        portal = Portal(BEHIND, [(['downloading release v1.1.0', "error: Couldn't reach GitHub"], False)])
        with self.assertRaisesRegex(ValueError, "keeps its code as it was: Couldn't reach GitHub"):
            self.run_update(portal)

    def test_takes_no_arguments(self):
        with self.assertRaises(ValueError):
            map_commands.check('update', {'agent': 'ed'})
        self.assertEqual(map_commands.check('update', {}), {})


if __name__ == '__main__':
    unittest.main()
