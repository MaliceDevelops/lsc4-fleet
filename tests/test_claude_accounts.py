"""Extra Claude accounts: from the alias to its config folder, and each account's own lock, pause, usage and sessions.
Offline: no CLI runs, and the home folder is a temporary one."""
import json, os, sys, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lsc4fleet.core import config
from lsc4fleet.matching import (claude_accounts, claude_sessions, claude_usage, cli_agents, cli_limits, harness,
                                model_calls)
from lsc4fleet.portal import settings_api, usage_limits

same = lambda p: os.path.normcase(os.path.realpath(p))


class Accounts(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.home / 'bin'
        self.work = self.home / 'accounts' / 'work'
        for d in (self.bin, self.work, self.home / '.claude'):
            d.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)))
        self.enterContext(patch.object(config, 'FIND_PATH', str(self.bin)))
        self.enterContext(patch.object(config, 'SETTINGS_FILE', str(self.home / 'settings.json')))
        self.enterContext(patch.object(config, 'STATE', str(self.home)))

    def script(self, name, text):
        (self.bin / name).write_text(text, encoding='utf-8')

    def agent(self, **more):
        return dict(name='sv', connect='claude-cli', api_model='claude-opus-5-6', jobs=1, **more)

    def saved(self):
        return config.load()['agents'][0]


class Resolve(Accounts):
    def test_scripts_that_set_the_folder(self):
        scripts = {
            'a.cmd': '@echo off\nrem set CLAUDE_CONFIG_DIR=C:\\no\nset "CLAUDE_CONFIG_DIR=%USERPROFILE%/accounts/work"\nclaude.exe %*\n',
            'b.bat': 'set CLAUDE_CONFIG_DIR=%USERPROFILE%/accounts/work&claude %*\n',
            'c.ps1': '$env:CLAUDE_CONFIG_DIR = "$HOME/accounts/work"\nclaude @args\n',
            'd': '#!/bin/sh\n# CLAUDE_CONFIG_DIR=/no\nCLAUDE_CONFIG_DIR=~/accounts/work exec claude "$@"\n',
            'e': '#!/bin/sh\nCLAUDE_CONFIG_DIR="$(cygpath -w "$HOME/accounts/work")" exec claude "$@"\n',
            'f.sh': "export CLAUDE_CONFIG_DIR='${HOME}/accounts/work'\n",
        }
        for name, text in scripts.items():
            with self.subTest(name):
                self.script(name, text)
                self.assertEqual(same(claude_accounts.resolve(name.split('.')[0])), same(self.work))

    def test_a_shell_alias_a_named_folder_and_a_path(self):
        (self.home / '.zshrc').write_text("alias ls='ls -G'\nalias claude-rc='CLAUDE_CONFIG_DIR=~/accounts/work claude'\n")
        (self.home / '.claude-two').mkdir()
        for alias, want in (('claude-rc', self.work), ('claude-two', self.home / '.claude-two'), ('~/accounts/work', self.work),
                            (str(self.work), self.work)):
            with self.subTest(alias):
                self.assertEqual(same(claude_accounts.resolve(alias)), same(want))

    def test_the_usual_sign_in_is_no_extra_account(self):
        for alias in ('', None, 'claude', '~/.claude'):
            self.assertEqual(claude_accounts.resolve(alias), '')

    def test_what_names_no_folder_is_refused(self):
        self.script('gone.cmd', 'set CLAUDE_CONFIG_DIR=%USERPROFILE%/not-there')
        self.script('odd', 'CLAUDE_CONFIG_DIR=$(pick-one) claude')
        self.script('plain.cmd', 'claude.exe %*')
        self.script('big.cmd', 'x' * claude_accounts.MAX + '\nset CLAUDE_CONFIG_DIR=%USERPROFILE%/accounts/work')
        for alias in ('gone', 'odd', 'plain', 'big', 'missing', '~/missing', 'accounts/work', 'a & b'):
            with self.subTest(alias), self.assertRaises(ValueError):
                claude_accounts.resolve(alias)

    def test_logs_and_the_board_never_get_the_path(self):
        self.assertEqual(claude_accounts.label('claude-work', 'C:/Users/me/.x'), 'claude-work')
        self.assertEqual(claude_accounts.label('C:/Users/me/.claude-b', 'C:/Users/me/.claude-b'), 'claude-b')


class Settings(Accounts):
    def test_save_resolves_keeps_and_clears(self):
        self.script('claude-work.cmd', 'set "CLAUDE_CONFIG_DIR=%USERPROFILE%/accounts/work"')
        settings_api.save_settings(dict(agents=[self.agent(claude_alias=' claude-work ', claude_dir='C:/from-the-page')]))
        self.assertEqual((self.saved()['claude_alias'], same(self.saved()['claude_dir'])), ('claude-work', same(self.work)))
        with patch.object(config, 'keys', return_value={}):
            self.assertEqual(same(config.workers()['sv']['claude_dir']), same(self.work))
        settings_api.save_settings(dict(agents=[self.agent()]))   # a client that doesn't know the setting
        self.assertEqual(self.saved()['claude_alias'], 'claude-work')
        (self.bin / 'claude-work.cmd').unlink()
        settings_api.save_settings(dict(agent_updates=dict(sv=dict(effort='high'))))   # the command is gone, the folder isn't
        self.assertEqual((self.saved()['effort'], same(self.saved()['claude_dir'])), ('high', same(self.work)))
        settings_api.save_settings(dict(agent_updates=dict(sv=dict(claude_alias=''))))
        self.assertFalse({'claude_alias', 'claude_dir'} & set(self.saved()))

    def test_a_bad_alias_saves_nothing_and_another_cli_has_none(self):
        settings_api.save_settings(dict(agents=[self.agent()]))
        before = config.load()
        for bad in ('missing', 7):
            with self.assertRaises(ValueError):
                settings_api.save_settings(dict(agent_updates=dict(sv=dict(claude_alias=bad))))
            self.assertEqual(config.load(), before)
        settings_api.save_settings(dict(agents=[dict(self.agent(claude_alias='missing'), connect='codex-cli')]))
        self.assertFalse({'claude_alias', 'claude_dir'} & set(self.saved()))

    def test_the_new_models_are_offered(self):
        ids = [m for m, _ in config.PRESETS['claude-cli']['models']]
        self.assertLessEqual({'claude-opus-5-6', 'claude-sonnet-5-6'}, set(ids))


class Running(Accounts):
    def setUp(self):
        super().setUp()
        self.dir = str(self.work).replace('\\', '/')
        self.main = dict(connect='claude-cli', api_model='m')
        self.extra = dict(self.main, claude_alias='claude-work', claude_dir=self.dir)

    def test_the_cli_runs_with_the_accounts_folder_and_no_other_sign_in(self):
        with patch.object(cli_agents.pinning, 'exe', return_value='claude'), \
                patch.dict(os.environ, ANTHROPIC_API_KEY='x', CLAUDE_CODE_OAUTH_TOKEN='y'):
            os.environ.pop('CLAUDE_CONFIG_DIR', None)
            (cmd, _, usual), (cmd2, _, extra) = [cli_agents.cli_cmd(b, 'W', 'H') for b in (self.main, self.extra)]
        self.assertEqual(cmd, cmd2)   # the same approved program
        self.assertEqual(same(extra['CLAUDE_CONFIG_DIR']), same(self.work))
        self.assertFalse(set(claude_accounts.OVERRIDES) & set(extra))
        self.assertNotIn('CLAUDE_CONFIG_DIR', usual)
        self.assertEqual(usual['ANTHROPIC_API_KEY'], 'x')

    def test_a_pause_and_a_running_call_hold_one_account_only(self):
        self.enterContext(patch.dict(harness.BACKENDS, main=self.main, extra=self.extra))
        self.enterContext(patch.object(model_calls, 'log_call'))
        self.enterContext(patch.object(cli_agents, 'quota', return_value=None))
        with patch.object(cli_agents, 'ask_cli', side_effect=RuntimeError('usage limit reached')), \
                self.assertRaisesRegex(cli_limits.Paused, r'claude-cli \(claude-work\) paused'):
            model_calls.ask('extra', [], [0, 0])
        self.assertEqual(cli_limits.paused(self.main), '')
        self.assertTrue(cli_limits.paused(self.extra))
        os.remove(cli_limits.path('claude-cli', self.dir))
        done = threading.Event()

        def other():
            with cli_limits.request(self.extra):
                done.set()
        with cli_limits.request(self.main):
            t = threading.Thread(target=other, daemon=True)
            t.start()
            self.assertTrue(done.wait(10))   # it doesn't wait for the usual account's call
            t.join(10)
            with cli_limits.request(self.extra), cli_limits.request(self.extra):
                pass
            with cli_limits.request(self.main):   # still held by this thread after another account's
                pass

    def test_usage_is_read_and_kept_per_account(self):
        (self.work / '.claude.json').write_text(json.dumps({'oauthAccount': {'organizationType': 'claude_max'}}))
        event = json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {'unifiedWindows': {
            'five_hour': {'utilization': .4, 'resetsAt': 4000000000}}}})
        with patch.object(cli_agents, 'CLAUDE_DIR', str(self.home / '.claude')):
            cli_agents.stream_event('claude-cli', event, None, None, self.dir)
        self.assertFalse((self.home / '.claude' / 'portal-cli-usage.json').exists())
        asked = self.enterContext(patch.object(claude_usage, 'refresh'))
        q = cli_agents.read_quota(self.extra)
        self.assertEqual((q['five'], q['plan']), (60.0, 'Max'))
        agents = [dict(self.extra, name='a'), dict(self.extra, name='b'), dict(self.main, name='c')]
        with patch.object(config, 'load', return_value={'agents': agents}), patch.object(config, 'workers', return_value={}), \
                patch.object(usage_limits.sessions, 'CODEX_HOMES', {}), patch.object(usage_limits.sessions, 'CLAUDE_HOMES', {}):
            subs = usage_limits.usage()['subscriptions']
        self.assertEqual([c.args for c in asked.call_args_list], [(self.dir,)] * 2)
        self.assertEqual([(s['id'], s['name'], s['windows'][0]['left']) for s in subs], [('claude-cli', 'Claude (claude-work)', 60.0)])

    def test_a_saved_chat_is_deleted_from_its_own_account(self):
        s = claude_sessions.Session('k', 'rules', self.dir)
        folder = self.work / 'projects' / ('C--' + claude_sessions.re.sub(r'[^A-Za-z0-9]', '-', os.path.basename(s.cwd)))
        folder.mkdir(parents=True)
        s.close()
        self.assertFalse(folder.exists())


if __name__ == '__main__':
    unittest.main()
