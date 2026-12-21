"""One Claude Code session per row: what is sent, when a new session opens, and that no saved chat is left behind."""
import json, os, tempfile, time, unittest
from pathlib import Path
from unittest.mock import patch

from lsc4fleet.matching import claude_sessions, cli_agents, cli_capabilities, search
from lsc4fleet.core import pinning

CAPS = frozenset({*claude_sessions.NEEDS, 'stream-json'})


class Sessions(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, CLAUDE_CONFIG_DIR=self.home))
        self.enterContext(patch.object(pinning, 'exe', return_value='claude'))
        self.probe = self.enterContext(patch.object(cli_capabilities, 'probe', return_value=('2.1.352', CAPS)))
        self.enterContext(patch.object(cli_agents, 'headless', self.claude))
        self.calls, self.fail = [], False

    def claude(self, b, cmd, prompt, cwd, env, usage, first):
        """Claude Code as far as the fleet sees it: it saves the session in a folder named after the one it runs in."""
        opened = next((cmd[cmd.index(f) + 1] for f in ('--session-id', '--resume') if f in cmd), None)
        system = Path(cmd[cmd.index('--system-prompt-file') + 1]).read_text(encoding='utf-8') if opened else None
        self.calls.append(dict(cmd=cmd, prompt=prompt, id=opened, resumed='--resume' in cmd, system=system))
        if opened:
            folder = Path(self.home, 'projects', claude_sessions.re.sub(r'[^A-Za-z0-9]', '-', cwd))
            folder.mkdir(parents=True, exist_ok=True)
            Path(folder, opened + '.jsonl').touch()
        if self.fail:
            raise RuntimeError('usage limit')
        return 'reply %d' % len(self.calls)

    def ask(self, messages, **more):
        b = dict(connect='claude-cli', api_model='m', cli_session=True, metrics={}, **more)
        return cli_agents.ask_cli(b, messages, [0, 0]), b['metrics']

    def left(self):
        return os.listdir(Path(self.home, 'projects')) if Path(self.home, 'projects').exists() else []

    def talk(self, n, messages=None):
        messages = messages or [dict(role='system', content='rules'), dict(role='user', content='packet')]
        for k in range(n):
            reply, _ = self.ask(messages)
            messages += [dict(role='assistant', content=reply), dict(role='user', content='feedback %d' % k)]
        return messages

    def test_later_replies_send_only_the_newest_message(self):
        with claude_sessions.row():
            self.talk(3)
            self.assertEqual([c['prompt'] for c in self.calls], ['packet', 'feedback 0', 'feedback 1'])
            self.assertEqual([c['resumed'] for c in self.calls], [False, True, True])
            self.assertEqual({c['system'] for c in self.calls}, {'rules'})
            self.assertEqual(len({c['id'] for c in self.calls}), 1)
            self.assertFalse(any('--no-session-persistence' in c['cmd'] for c in self.calls))
            self.assertEqual(len(self.left()), 1)
        self.assertEqual(self.left(), [])   # the row is over

    def test_a_changed_conversation_opens_a_new_session(self):
        with claude_sessions.row():
            messages = self.talk(2)
            del messages[2:4]   # an old exchange folded away
            self.ask(messages)
            self.assertEqual([c['resumed'] for c in self.calls], [False, True, False])
            self.assertIn('feedback 1', self.calls[-1]['prompt'])
            self.assertIn('reply 2', self.calls[-1]['prompt'])   # the whole conversation, but the system prompt
            self.assertNotIn('=== SYSTEM ===', self.calls[-1]['prompt'])
            self.assertEqual(len(self.left()), 1)   # the first one's file is gone

    def test_after_a_failed_call_it_starts_again(self):
        with claude_sessions.row():
            messages = self.talk(1)
            self.fail = True
            with self.assertRaises(RuntimeError):
                self.ask(messages)
            self.assertEqual(self.left(), [])
            self.fail = False
            self.ask(messages)
            self.assertFalse(self.calls[-1]['resumed'])

    def test_search_loop_resumes_until_it_folds_or_restarts(self):
        class Search:
            def summary(self, fresh=False):
                return 'summary'
        with claude_sessions.row():
            t = search.Talk('rules', 'packet')
            for k in range(search.KEEP + search.FOLD + 1):
                reply, _ = self.ask(t.messages('\n%d compiles left' % (9 - k)))
                t.add(reply, 'feedback %d' % k, Search())
            want = [False] + [True] * (search.KEEP + search.FOLD - 1) + [False]
            self.assertEqual([c['resumed'] for c in self.calls], want)
            t.restart('r', Search(), True)
            self.ask(t.messages(''))
            self.assertFalse(self.calls[-1]['resumed'])

    def test_off_outside_a_row_or_with_an_old_cli_nothing_changes(self):
        messages = [dict(role='system', content='rules'), dict(role='user', content='packet')]

        def alone(**more):
            self.ask(messages, **more)
            self.assertIn('--no-session-persistence', self.calls[-1]['cmd'])
            self.assertEqual(self.calls[-1]['prompt'], cli_agents.transcript(messages))
        alone()   # no row
        with claude_sessions.row():
            b = dict(connect='claude-cli', api_model='m', metrics={})   # the setting is off
            cli_agents.ask_cli(b, messages, [0, 0])
            self.assertIn('--no-session-persistence', self.calls[-1]['cmd'])
            self.probe.return_value = '2.0.1', frozenset({'stream-json', '--resume', '--session-id'})
            alone()
        self.assertEqual(self.left(), [])

    def test_other_clis_never_use_a_session(self):   # even with the setting on by hand
        messages = [dict(role='system', content='rules'), dict(role='user', content='packet')]
        for connect in ('codex-cli', 'agy-cli', 'opencode-cli'):
            with self.subTest(connect), patch.object(cli_agents, 'codex_check'), claude_sessions.row(), \
                    patch.dict(os.environ, LSC4_AGY_TRANSPORT='headless'):
                b = dict(connect=connect, api_model='m', cli_session=True, metrics={})
                cli_agents.ask_cli(b, messages, [0, 0])
                self.assertTrue(self.calls[-1]['prompt'].endswith(cli_agents.transcript(messages)))
                self.assertIsNone(self.calls[-1]['id'])
                self.assertNotIn('session', b['metrics'])

    def test_sweep_takes_only_old_folders_of_ours(self):
        names = ['C--Temp-lsc4-row-abc', 'C--Temp-lsc4-row-new', 'C--my-project']
        for n in names:
            Path(self.home, 'projects', n).mkdir(parents=True)
        old = time.time() - claude_sessions.STALE - 60
        for n in (names[0], names[2]):
            os.utime(Path(self.home, 'projects', n), (old, old))
        claude_sessions.sweep()
        self.assertEqual(sorted(self.left()), sorted(names[1:]))


class Events(unittest.TestCase):
    def test_a_system_event_with_a_name_is_no_reply(self):   # Claude Code 2.1.352 sends one before every answer
        line = json.dumps(dict(type='system', subtype='ui_invalidate', event='ui.render'))
        self.assertIsNone(cli_agents.stream_event('claude-cli', line, None, None))


if __name__ == '__main__':
    unittest.main()
