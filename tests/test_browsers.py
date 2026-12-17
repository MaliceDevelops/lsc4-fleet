"""The browser start.cmd's window opens a page in (settings "browser"): where each one is looked for, what opens the
page, and what the settings page may save. No browser is started: Popen and webbrowser are fakes."""
import os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.core import browsers, config
from lsc4fleet.portal import settings_api

WINDOWS_ENV = {'ProgramFiles': r'C:\Program Files', 'ProgramFiles(x86)': r'C:\Program Files (x86)',
               'LOCALAPPDATA': r'C:\Users\someone\AppData\Local'}


class TestFind(unittest.TestCase):
    def windows(self, name, files):
        return browsers.command(name, platform='win32', env=WINDOWS_ENV, isfile=lambda p: p in files)

    def test_windows_install_folders_only(self):
        firefox = os.path.join(r'C:\Program Files', r'Mozilla Firefox\firefox.exe')
        self.assertEqual(self.windows('firefox', {firefox}), [firefox])
        mine = os.path.join(r'C:\Users\someone\AppData\Local', r'Google\Chrome\Application\chrome.exe')
        machine = os.path.join(r'C:\Program Files (x86)', r'Google\Chrome\Application\chrome.exe')
        self.assertEqual(self.windows('chrome', {mine}), [mine])   # an install just for you
        self.assertEqual(self.windows('chrome', {mine, machine}), [machine])   # Program Files first
        self.assertIsNone(self.windows('brave', {firefox, mine}))   # not installed
        self.assertIsNone(self.windows('', {firefox}))   # '': the default browser
        self.assertIsNone(self.windows('safari', {firefox}))   # none on Windows
        no_folders = browsers.command('firefox', platform='win32', env={}, isfile=lambda p: True)
        self.assertIsNone(no_folders)

    def test_mac_applications(self):
        apps = {'/Applications/Brave Browser.app', '/Users/someone/Applications/Firefox.app'}
        home = {'HOME': '/Users/someone'}
        find = lambda n: browsers.command(n, platform='darwin', env=home, isdir=apps.__contains__)
        self.assertEqual(find('brave'), ['/usr/bin/open', '-a', '/Applications/Brave Browser.app'])
        self.assertEqual(find('firefox'), ['/usr/bin/open', '-a', '/Users/someone/Applications/Firefox.app'])
        self.assertIsNone(find('safari'))

    def test_linux_system_folders_not_path(self):
        looked = []
        def which(exe, path):
            looked.append(path)
            return '/usr/bin/google-chrome-stable' if exe == 'google-chrome-stable' else None
        with patch.object(browsers.shutil, 'which', which):
            self.assertEqual(browsers.command('chrome', platform='linux'), ['/usr/bin/google-chrome-stable'])
            self.assertIsNone(browsers.command('opera', platform='linux'))
        self.assertEqual(set(looked), {os.pathsep.join(browsers.LINUX_DIRS)})

    def test_found_lists_installed_ones_in_order(self):
        with patch.object(browsers, 'command', lambda n: n in ('vivaldi', 'firefox') and ['x']):
            self.assertEqual(browsers.found(), [{'name': 'firefox', 'label': 'Firefox'},
                                                {'name': 'vivaldi', 'label': 'Vivaldi'}])


class TestOpen(unittest.TestCase):
    def setUp(self):
        self.popen, self.default = Mock(), Mock(return_value=True)
        fakes = ((browsers.subprocess, 'Popen', self.popen), (browsers.webbrowser, 'open', self.default))
        for module, name, fake in fakes:
            stub = patch.object(module, name, fake)
            stub.start()
            self.addCleanup(stub.stop)

    def test_chosen_browser_gets_the_page(self):
        with patch.object(browsers, 'command', lambda n: [r'C:\Program Files\Mozilla Firefox\firefox.exe']):
            self.assertTrue(browsers.open_page('http://127.0.0.1:8787/agents.html#pass', 'firefox'))
        self.assertEqual(self.popen.call_args.args[0], [r'C:\Program Files\Mozilla Firefox\firefox.exe',
                                                       'http://127.0.0.1:8787/agents.html#pass'])
        self.default.assert_not_called()

    def test_default_when_none_chosen_missing_or_unknown(self):
        with patch.object(browsers, 'command', lambda n: None):
            browsers.open_page('http://a/', 'brave')   # chosen, then uninstalled
        with patch.object(browsers, 'command', lambda n: ['/bin/sh']):
            browsers.open_page('http://b/', '')
            browsers.open_page('http://c/', 'sh')   # never a name outside the list
        self.assertEqual([c.args[0] for c in self.default.call_args_list], ['http://a/', 'http://b/', 'http://c/'])
        self.popen.assert_not_called()

    def test_reads_the_setting_at_each_open(self):
        found = []
        with patch.object(browsers, 'command', lambda n: found.append(n) or ['edge.exe']), \
                patch.object(browsers.config, 'load', lambda: {'browser': 'edge'}):
            browsers.open_page('http://d/')
        self.assertEqual(found, ['edge'])
        self.assertEqual(self.popen.call_args.args[0], ['edge.exe', 'http://d/'])


class TestSetting(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        stub = patch.object(config, 'SETTINGS_FILE', str(Path(temp.name) / 'settings.json'))
        stub.start()
        self.addCleanup(stub.stop)
        config.save(dict(agents=[]))

    def test_default_then_saved_from_the_list_only(self):
        self.assertEqual(config.load()['browser'], '')
        settings_api.save_settings({'browser': ' Firefox '})
        self.assertEqual(config.load()['browser'], 'firefox')
        with self.assertRaises(ValueError):
            settings_api.save_settings({'browser': r'C:\evil.exe'})
        self.assertEqual(config.load()['browser'], 'firefox')
        settings_api.save_settings({'max_prs': 2})   # a save without it keeps it
        self.assertEqual(config.load()['browser'], 'firefox')
        settings_api.save_settings({'browser': ''})
        self.assertEqual(config.load()['browser'], '')


if __name__ == '__main__':
    unittest.main()
