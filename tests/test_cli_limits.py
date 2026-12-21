"""Offline checks of shared CLI holds. Neither a model nor an account is contacted."""
import concurrent.futures, os, sys, tempfile, threading, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lsc4fleet.core import config
from lsc4fleet.matching import cli_agents, cli_limits, harness, model_calls


class Limits(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.enterContext(patch.object(config, 'STATE', d.name))
        self.enterContext(patch.dict(harness.BACKENDS, {
            'one': dict(connect='codex-cli', api_model='gpt-6-astra'),
            'two': dict(connect='codex-cli', api_model='gpt-6.3-astra'),
            'other': dict(connect='claude-cli', api_model='claude-fable-5-2'),
        }))
        self.enterContext(patch.object(model_calls, 'log_call'))
        self.real_quota = cli_agents.quota
        self.enterContext(patch.object(cli_agents, 'quota', return_value=None))
        self.enterContext(patch.object(cli_agents.cli_capabilities, 'probe', return_value=('1.0.0', set())))

    def ask(self, name, test=False):
        return model_calls.ask(name, [], [0, 0], test_cli=test)

    def test_queued_calls_observe_refusal(self):
        ready, release = threading.Event(), threading.Event()

        def fail(*a):
            ready.set()
            release.wait(5)
            raise RuntimeError('HTTP 429 usage limit reached, retry-after: 120')
        with patch.object(cli_agents, 'ask_cli', side_effect=fail) as call, concurrent.futures.ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.ask, 'one')
            self.assertTrue(ready.wait(5))
            second = pool.submit(self.ask, 'two')
            release.set()
            for task in first, second:
                with self.assertRaisesRegex(cli_limits.Paused, 'reset'):
                    task.result(timeout=5)
            self.assertEqual(call.call_count, 1)
        with patch.object(cli_agents, 'ask_cli', return_value='ok') as call:
            with self.assertRaises(cli_limits.Paused):
                self.ask('two', test=True)
            self.assertEqual(self.ask('other'), 'ok')
            self.assertEqual(call.call_count, 1)
            with patch.object(cli_limits.time, 'time', return_value=4000000000):
                self.assertEqual(self.ask('two'), 'ok')

    def test_manual_recovery_only_after_success(self):
        with patch.object(cli_agents, 'ask_cli', side_effect=[RuntimeError('403 suspended private-detail'),
                                                            RuntimeError('service unavailable'), 'ok', 'ok']) as call:
            with self.assertRaises(cli_limits.Paused):
                self.ask('one')
            self.assertNotIn('private-detail', Path(cli_limits.path('codex-cli')).read_text())
            with self.assertRaisesRegex(RuntimeError, 'unavailable'):
                self.ask('two', test=True)
            with self.assertRaisesRegex(cli_limits.Paused, 'Test'):
                self.ask('one')
            self.assertEqual(self.ask('one', test=True), 'ok')
            self.assertEqual(self.ask('two'), 'ok')
            self.assertEqual(call.call_count, 4)

    def test_error_formats(self):
        with patch.object(cli_limits.time, 'time', return_value=1800000000):
            for err in ['429 [reset 1800000010]', '{"error":"rate_limit","resetsAt":1800000010000}']:
                self.assertEqual(cli_limits.pause_for(err)['until'], 1800000070)
            for err in ['usage limit reached', 'not logged in', 'RESOURCE_EXHAUSTED', 'token expired', 'authentication_error', 'account disabled']:
                self.assertEqual(cli_limits.pause_for(err)['until'], 0)
            self.assertIsNone(cli_limits.pause_for('ordinary network timeout'))
            # a 5-hour and a weekly reset in one refusal: the earliest, not the latest; past ones are ignored
            err = ('{"type":"rate_limit_event","rate_limit_info":{"status":"rejected","resetsAt":1800000010}}\n'
                   '{"type":"rate_limit_event","rate_limit_info":{"status":"allowed","resetsAt":1800090000}}\n'
                   '{"resetsAt":1799999000} usage limit reached')
            self.assertEqual(cli_limits.pause_for(err), {'reason': 'usage limit', 'until': 1800000070,
                                                        'resets': [1800000070, 1800090060]})

    def test_usage_refusal_blocks_models_and_usage_probes(self):
        with patch.object(cli_agents, 'read_quota', side_effect=RuntimeError('401 Not authenticated')) as read:
            for worker in ('one', 'two'):
                with self.assertRaises(cli_limits.Paused):
                    self.real_quota(harness.BACKENDS[worker])
            self.assertEqual(read.call_count, 1)
        with patch.object(cli_agents, 'ask_cli') as ask, self.assertRaises(cli_limits.Paused):
            self.ask('two')
        ask.assert_not_called()

    def test_cancel_while_queued(self):
        cancel = threading.Event()
        with cli_limits.request(harness.BACKENDS['one']), concurrent.futures.ThreadPoolExecutor(1) as pool, \
                patch.object(cli_agents, 'ask_cli') as ask:
            future = pool.submit(model_calls.ask, 'one', [], [0, 0], cancel=cancel)
            cancel.set()
            with self.assertRaises(InterruptedError):
                future.result(timeout=3)
            ask.assert_not_called()

    def test_failure_before_truncation(self):
        run = SimpleNamespace(returncode=1, stdout='{"error":"usage_limit_reached"}', stderr='x'*400)
        with patch.object(cli_agents, 'cli_cmd', return_value=(['fake'], '', {})), \
             patch.object(cli_agents, 'codex_check'), patch.object(cli_agents.cli_process, 'run', return_value=run):
            with self.assertRaises(cli_limits.Paused):
                self.ask('one')
            self.assertTrue(cli_limits.paused(harness.BACKENDS['two']))

    def test_native_codex_authentication(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, CODEX_HOME=home), \
             patch.object(cli_agents.pinning, 'exe', return_value='codex'), patch.object(cli_agents, 'codex_check'):
            def run(argv, **kw):
                self.assertIn('--ignore-user-config', argv)
                self.assertIn('--ephemeral', argv)
                self.assertEqual(kw['env']['CODEX_HOME'], home)
                self.assertFalse(Path(kw['env']['HOME'], 'auth.json').exists())
                Path(argv[argv.index('-o')+1]).write_text('ok')
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            with patch.object(cli_agents.cli_process, 'run', run), patch.object(os, 'link', side_effect=AssertionError):
                Path(home, 'auth.json').write_text('fake')
                self.assertEqual(self.ask('one'), 'ok')
                self.assertEqual(Path(home, 'auth.json').read_text(), 'fake')
