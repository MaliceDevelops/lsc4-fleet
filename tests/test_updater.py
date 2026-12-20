"""Settings > Update (lsc4fleet/portal/updater.py): the copy skips your files; a failure changes nothing."""
import email.message
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.portal import updater


def tree(root, files):
    for rel, data in files.items():
        os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
        with open(os.path.join(root, rel), 'wb') as f:
            f.write(data)


def snapshot(root):
    out = {}
    for d, _, names in os.walk(root):
        for n in names:
            with open(os.path.join(d, n), 'rb') as f:
                out[os.path.relpath(f.name, root).replace('\\', '/')] = f.read()
        if not names and d != root:
            out[os.path.relpath(d, root).replace('\\', '/') + '/'] = None   # an empty folder counts too
    return out


UPSTREAM = {'fleet.py': b'new fleet', 'requirements.txt': b'same', 'lsc4fleet/a.py': b'same a',
            'lsc4fleet/new/b.py': b'new b', 'portal/settings.html': b'new page',
            # never in the repo's zip, but never written if they were
            'settings.json': b'{"theirs": 1}', 'keys.json': b'{}', 'state/x.json': b'theirs',
            '.venv/pyvenv.cfg': b'theirs', 'portal/js/main.js': b'theirs',
            'portal-src/node_modules/t/index.js': b'theirs'}
MINE = {'fleet.py': b'old fleet', 'requirements.txt': b'same', 'lsc4fleet/a.py': b'same a',
        'portal/settings.html': b'old page', 'settings.json': b'{"mine": 1}', 'keys.json': b'{"k": "mine"}',
        'state/fleet-ed.log': b'mine', '.venv/pyvenv.cfg': b'mine', 'portal/js/main.js': b'built here',
        'my-notes.txt': b'mine only'}


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.src, self.dst = self.tmp + '/src', self.tmp + '/dst'
        tree(self.src, UPSTREAM)
        tree(self.dst, MINE)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_copy_skips_user_files(self):
        self.assertEqual(updater.install(self.src, self.dst), 3)   # fleet.py, the page and the new b.py
        new = {'fleet.py': b'new fleet', 'lsc4fleet/new/b.py': b'new b', 'portal/settings.html': b'new page'}
        self.assertEqual(snapshot(self.dst), dict(MINE, **new))

    def test_failure_leaves_install_unchanged(self):
        before = snapshot(self.dst)
        real_copy, real_replace = shutil.copy2, os.replace
        calls = []

        def copy_fails(*a, **k):   # the disk fills up on the second file
            calls.append(a)
            if len(calls) == 2:
                raise OSError('disk full')
            return real_copy(*a, **k)

        def swap_fails(a, b):   # Windows: a file in use, part way through the renames
            calls.append(a)
            if len(calls) == 4:
                raise PermissionError('in use')
            return real_replace(a, b)

        for what, fake in (('copy2', copy_fails), ('replace', swap_fails)):
            with self.subTest(what):
                calls.clear()
                with patch.object(updater.shutil if what == 'copy2' else updater.os, what, fake):
                    with self.assertRaises(OSError):
                        updater.install(self.src, self.dst)
                self.assertEqual(snapshot(self.dst), before)


def zipped(files, top='lsc4-fleet-' + 'a' * 40):
    b = io.BytesIO()
    with zipfile.ZipFile(b, 'w') as z:
        for rel, data in files.items():
            z.writestr(top + '/' + rel, data)
    return b.getvalue()


class Update(unittest.TestCase):
    def test_failed_copy_restarts_the_workers_on_the_old_code(self):
        with tempfile.TemporaryDirectory() as dst:
            tree(dst, MINE)
            before = snapshot(dst)
            cmds = []
            with patch.object(updater.config, 'HERE', dst), \
                 patch.object(updater, 'channel', return_value='beta'), \
                 patch.object(updater, 'is_git', return_value=False), \
                 patch.object(updater, 'current', return_value=None), \
                 patch.object(updater, 'newest', return_value={'sha': 'a' * 40, 'date': ''}), \
                 patch.object(updater, 'fetch', return_value=zipped(UPSTREAM)), \
                 patch.object(updater.settings_api, 'fleet_running', return_value=['ed']), \
                 patch.object(updater.settings_api, 'fleet_cmd', side_effect=lambda *a: cmds.append(a) or ''), \
                 patch.object(updater.shutil, 'copy2', side_effect=OSError('disk full')), \
                 patch.object(updater, 'restart') as restart:
                with self.assertRaises(OSError):
                    updater.update(lambda line: None)
            self.assertEqual(cmds, [('--stop',), ('--up',)])
            restart.assert_not_called()
            self.assertEqual(snapshot(dst), before)

    def test_stable_installs_the_release_zip_and_records_its_tag(self):
        with tempfile.TemporaryDirectory() as dst:
            tree(dst, MINE)
            got = []
            rel = {'sha': 'b' * 40, 'date': '', 'tag': 'v1.0.0', 'title': 'v1.0.0', 'notes': ''}
            built = type('Done', (), {'returncode': 0, 'stdout': '', 'stderr': ''})()
            with patch.object(updater.config, 'HERE', dst), \
                 patch.object(updater, 'RECORD', dst + '/state/update.json'), \
                 patch.object(updater, 'channel', return_value='stable'), \
                 patch.object(updater, 'is_git', return_value=False), \
                 patch.object(updater, 'current', return_value=None), \
                 patch.object(updater, 'release', return_value=rel), \
                 patch.object(updater, 'newest', side_effect=AssertionError('stable never asks for main')), \
                 patch.object(updater, 'fetch', side_effect=lambda url: got.append(url) or zipped(UPSTREAM)), \
                 patch.object(updater.settings_api, 'fleet_running', return_value=[]), \
                 patch.object(updater.subprocess, 'run', return_value=built), \
                 patch.object(updater, 'restart') as restart:
                updater.update(lambda line: None)
                with open(dst + '/state/update.json', encoding='utf-8') as f:
                    record = json.load(f)
                with open(dst + '/fleet.py', 'rb') as f:
                    self.assertEqual(f.read(), b'new fleet')
            self.assertEqual(got, ['https://github.com/MaliceDevelops/lsc4-fleet/archive/refs/tags/v1.0.0.zip'])
            self.assertEqual((record['tag'], record['sha']), ('v1.0.0', 'b' * 40))
            restart.assert_called_once_with(False)

    def test_no_release_says_so_and_offers_nothing(self):
        def fetch(url):
            if url.endswith('/releases/latest'):
                raise LookupError(url)
            raise AssertionError('nothing more is fetched: ' + url)

        with patch.object(updater, 'channel', return_value='stable'), patch.object(updater, 'fetch', fetch), \
             patch.object(updater, 'current', return_value=None), patch.object(updater, 'restart') as restart:
            view = updater.check()
            self.assertEqual(view['note'], 'No release yet; switch to Beta to follow main')
            self.assertNotIn('newest', view)
            with self.assertRaisesRegex(RuntimeError, 'No release yet'):
                updater.update(lambda line: None)
        restart.assert_not_called()

    def test_unpack_refuses_a_zip_that_isnt_the_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                updater.unpack(zipped({'README.md': b'x'}), tmp)
            with self.assertRaises(RuntimeError):
                updater.unpack(b'not a zip', tmp)
            self.assertTrue(updater.unpack(zipped(UPSTREAM), tmp).endswith('lsc4-fleet-' + 'a' * 40))


class Channel(unittest.TestCase):
    def test_moonshot_tracks_only_its_own_branch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(updater.config, 'SETTINGS_FILE', tmp + '/settings.json'):
            updater.settings_api.save_settings({'update_channel': 'moonshot'})
            self.assertEqual(updater.channel(), 'moonshot')
            sha = 'a' * 40
            data = json.dumps({'sha': sha, 'commit': {'committer': {'date': 'today'}}})
            with patch.object(updater, 'fetch', return_value=data) as fetch, patch.object(updater, 'current', return_value=sha):
                self.assertEqual(updater.ask()['newest']['sha'], sha)
                fetch.assert_called_once_with(updater.API + '/commits/moonshot')
            url = 'https://github.com/' + updater.REPO
            with patch.object(updater.config, 'git', side_effect=[url, 'main']):
                with self.assertRaisesRegex(RuntimeError, 'checkout moonshot'):
                    updater.git_ready('moonshot')
            with patch.object(updater.config, 'git', side_effect=[url, 'moonshot', '']):
                updater.git_ready('moonshot')

    def test_moonshot_fetch_and_fast_forward(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree(tmp, MINE)
            sha = 'a' * 40
            from pathlib import Path
            req = Path(tmp, 'requirements.txt').read_text()
            replies = ['https://github.com/' + updater.REPO, 'moonshot', '', '', sha, req, '']
            with patch.object(updater.config, 'HERE', tmp), patch.object(updater, 'is_git', return_value=True), \
                 patch.object(updater, 'channel', return_value='moonshot'), patch.object(updater, 'current', return_value='b' * 40), \
                 patch.object(updater.config, 'git', side_effect=replies) as git, patch.object(updater.config, 'write'), \
                 patch.object(updater.settings_api, 'fleet_running', return_value=[]), patch.object(updater, 'restart'), \
                 patch.object(updater.subprocess, 'run') as build:
                build.return_value.returncode = 0
                updater.update(lambda line: None)
            self.assertEqual(git.call_args_list[3].args, ('fetch', '-q', 'origin', 'moonshot'))
            self.assertEqual(git.call_args_list[-1].args, ('merge', '--ff-only', '-q', 'FETCH_HEAD'))

    def test_channel_saved_in_settings(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(updater.config, 'SETTINGS_FILE', tmp + '/settings.json'):
            self.assertEqual(updater.channel(), 'stable')   # the default
            updater.settings_api.save_settings({'update_channel': 'beta'})
            with open(tmp + '/settings.json', encoding='utf-8') as f:
                self.assertEqual(json.load(f)['update_channel'], 'beta')
            self.assertEqual(updater.channel(), 'beta')
            with self.assertRaises(ValueError):
                updater.settings_api.save_settings({'update_channel': 'nightly'})
            self.assertEqual(updater.channel(), 'beta')


class Check(unittest.TestCase):
    def test_plain_messages(self):
        limit = email.message.Message()
        limit['X-RateLimit-Remaining'], limit['X-RateLimit-Reset'] = '0', '2000000000'
        for err, says in ((urllib.error.HTTPError('u', 403, 'rate', limit, None), '60 checks an hour'),
                          (urllib.error.URLError('no network'), "Couldn't reach GitHub")):
            with self.subTest(says), patch.object(updater.urllib.request, 'urlopen', side_effect=err), \
                 patch.object(updater, 'channel', return_value='beta'), \
                 patch.object(updater, 'current', return_value=None):
                view = updater.check()
                self.assertIn(says, view['error'])
                self.assertNotIn('newest', view)


if __name__ == '__main__':
    unittest.main()
