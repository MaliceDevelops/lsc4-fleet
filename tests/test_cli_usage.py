"""Subscription usage readings, cutoff validation and stopping work before a failed model call."""
import contextlib, json, os, sys, tempfile, time, types, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lsc4fleet.core import config
from lsc4fleet.matching import cli_agents, cli_limits, cli_process, harness, helper, model_calls
from lsc4fleet.portal import settings_api, usage_limits


class Parsers(unittest.TestCase):
    def test_agy_ignores_claude_and_gpt_budgets(self):
        out = ('Gemini Models\tWeekly Limit Remaining\t75%\t2026-12-19T22:31:34Z\r\n'
               'Claude and GPT models\tFive Hour Limit Remaining\t100%\t\r\n'
               'Claude and GPT models\tWeekly Limit Remaining\t5%\t\r\n')
        self.assertEqual(cli_agents.agy_quota(out, 'claude-opus-5-5'), dict(five=None, week=75,
                                                                            resets=0, week_resets=1797719494))

    def test_agy_missing_five_hour_is_not_an_error(self):
        out = 'Gemini Models\tWeekly Limit Remaining\t80%\r\n'
        self.assertEqual(cli_agents.agy_quota(out), dict(five=None, week=80, resets=0, week_resets=0))

    def test_claude_cache_and_missing_window(self):
        with tempfile.TemporaryDirectory() as home:
            cfg = home + '/.claude.json'
            json.dump({'oauthAccount': {'organizationType': 'claude_pro'}, 'cachedUsageUtilization': {
                'fetchedAtMs': 1000, 'utilization': {'seven_day': {'utilization': 19, 'resets_at': None}}}},
                open(cfg, 'w'))
            a = cli_agents.claude_account(home, cfg)
            self.assertEqual(a['plan'], 'Pro')
            self.assertIsNone(a['windows']['five'])
            self.assertEqual(a['windows']['week'], {'used': 19.0, 'resets': 0})
            with open(home + '/portal-statusline.json', 'w') as f:
                json.dump({'rate_limits': {'five_hour': {'used_percentage': 42, 'resets_at': 1796700000},
                                           'seven_day': {'used_percentage': 7, 'resets_at': None}}}, f)
            a = cli_agents.claude_account(home, cfg)
            self.assertEqual(a['src'], 'status line')
            self.assertEqual(a['windows']['five'], {'used': 42.0, 'resets': 1796700000})
            with open(home + '/portal-statusline.json', 'w', encoding='utf-8-sig') as f:
                json.dump({'rate_limits': {'five_hour': {'used_percentage': 61, 'resets_at': 1796700000}}}, f)
            a = cli_agents.claude_account(home, cfg)
            self.assertEqual(a['windows']['five'], {'used': 61.0, 'resets': 1796700000})

    def test_claude_cli_reading_beats_other_sessions(self):
        now = time.time()
        five, week = int(now) + 3600, int(now) + 86400
        event = {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'allowed', 'unifiedWindows': {
            'five_hour': {'utilization': 0.44, 'resetsAt': five, 'status': 'allowed'},
            'seven_day': {'utilization': 0.32, 'resetsAt': week, 'status': 'allowed'}}}}
        with tempfile.TemporaryDirectory() as home:
            cfg = home + '/.claude.json'
            json.dump({'oauthAccount': {'organizationType': 'claude_pro'}}, open(cfg, 'w'))
            line = lambda rl: json.dump({'rate_limits': rl}, open(home + '/portal-statusline.json', 'w'))
            # an idle session (no 5-hour window, an old weekly figure) or another account's (another reset)
            line({'seven_day': {'used_percentage': 99, 'resets_at': week + 39600}})
            with patch.object(cli_agents, 'CLAUDE_DIR', home):
                cli_agents.stream_event('claude-cli', json.dumps(event), lambda: None, None)
            a = cli_agents.claude_account(home, cfg)
            self.assertEqual(a['src'], 'Claude CLI')
            self.assertEqual(a['windows'], {'five': {'used': 44.0, 'resets': five}, 'week': {'used': 32.0, 'resets': week}})
            # the same window read later by a session on this account, with more used: that one
            line({'five_hour': {'used_percentage': 50, 'resets_at': five}, 'seven_day': {'used_percentage': 11, 'resets_at': week}})
            a = cli_agents.claude_account(home, cfg)
            self.assertEqual((a['src'], a['windows']['five']['used'], a['windows']['week']['used']),
                             ('Claude CLI, status line', 50.0, 32.0))
            # the fleet's reading of a window that has reset since says nothing about now
            cli_agents.claude_rate_event({'rate_limit_info': {'unifiedWindows': {
                'five_hour': {'utilization': 0.9, 'resetsAt': int(now) - 60}}}}, home)
            self.assertEqual(cli_agents.claude_account(home, cfg)['windows']['five']['used'], 50.0)
            for bad in ({'rate_limit_info': 'x'}, {'rate_limit_info': {'unifiedWindows': {'five_hour': {'utilization': 'x'}}}}, {}):
                cli_agents.claude_rate_event(bad, home)   # ignored
            self.assertEqual(json.load(open(home + cli_agents.CLAUDE_OWN))['windows']['five']['used'], 90.0)

    def test_claude_quota_converts_used_to_remaining(self):
        raw = {'plan': 'Max', 'src': 'status line', 'read': 50, 'windows': {
            'five': {'used': 42.0, 'resets': 100}, 'week': {'used': 7.0, 'resets': 200}}}
        with patch.object(cli_agents, 'CLAUDE_DIR', 'C:/c'), patch.object(cli_agents, 'CLAUDE_CONFIG', 'C:/c.json'), \
                patch.object(cli_agents, 'claude_account', return_value=raw):
            q = cli_agents.claude_quota()
        self.assertEqual((q['five'], q['week'], q['resets'], q['week_resets']), (58.0, 93.0, 100, 200))

    def test_opencode_usage_response(self):
        payload = {'location': {'directory': 'D:/x'}, 'data': {
            'workspace': {'id': 'org', 'name': 'Personal'},
            'go': {'rolling': {'percent': 3, 'limited': False, 'resetsAt': 1797458754000},
                   'weekly': {'percent': 1, 'limited': False, 'resetsAt': 1797811200000},
                   'monthly': {'percent': 0, 'limited': True, 'resetsAt': 1800071844000}}}}
        a = cli_agents.opencode_usage(payload)
        self.assertEqual(a['plan'], 'Personal')
        self.assertEqual(a['windows']['five']['used'], 3.0)
        self.assertEqual(a['windows']['five']['resets'], 1797458754)
        self.assertTrue(a['windows']['month']['limited'])
        self.assertIsNone(cli_agents.opencode_usage({'location': {}, 'data': None}))

    def test_opencode_quota_three_windows(self):
        raw = {'plan': 'Personal', 'src': 'OpenCode CLI', 'at': 12, 'windows': {
            'five': {'used': 10, 'resets': 100, 'limited': False},
            'week': {'used': 20, 'resets': 200, 'limited': False},
            'month': {'used': 30, 'resets': 300, 'limited': True}}}
        with patch.object(cli_agents, 'opencode_account', return_value=raw):
            q = cli_agents.opencode_quota()
        self.assertEqual((q['five'], q['week'], q['month']), (90.0, 80.0, 70.0))
        self.assertEqual((q['resets'], q['week_resets'], q['month_resets']), (100, 200, 300))
        self.assertTrue(q['limited']['month'])


class Cutoffs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.settings = {'usage_cutoffs': {}}
        self.enterContext(patch.object(config, 'STATE', self.dir.name))
        self.enterContext(patch.object(config, 'load', side_effect=lambda: dict(self.settings)))
        self.enterContext(patch.dict(harness.BACKENDS, {'codex': dict(connect='codex-cli', api_model='gpt'),
                                                        'claude': dict(connect='claude-cli', api_model='claude')}))
        self.enterContext(patch.object(model_calls, 'log_call'))
        self.enterContext(patch.object(cli_agents.cli_capabilities, 'probe', return_value=('1.0', set())))
        self.enterContext(patch.object(cli_process, 'check'))

    def test_clean_cutoffs_validation(self):
        self.assertEqual(cli_limits.clean_cutoffs({'claude-cli': {'five': '10', 'week': 0}}),
                         {'claude-cli': {'five': 10}})
        for bad in ({'nope': {'five': 1}}, {'codex-cli': {'month': 1}}, {'claude-cli': {'five': 100}},
                    {'claude-cli': {'five': True}}, {'claude-cli': {'five': 'abc'}}, []):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cli_limits.clean_cutoffs(bad)

    def test_cutoff_stops_before_model_call(self):
        now = 1800000000
        self.settings['usage_cutoffs'] = {'codex-cli': {'five': 10, 'week': 5}}
        q = dict(five=9, week=50, resets=now + 1800, week_resets=0, limited={})
        with patch.object(cli_limits.time, 'time', return_value=now), \
                patch.object(cli_agents, 'quota', return_value=q), \
                patch.object(cli_agents, 'ask_cli') as ask:
            with self.assertRaises(cli_limits.Paused) as got:
                model_calls.ask('codex', [], [0, 0])
            self.assertIn('cutoff 10%', str(got.exception))
            ask.assert_not_called()
            saved = json.load(open(cli_limits.path('codex-cli'), encoding='utf-8'))
            self.assertEqual(saved['until'], now + 1860)
            with patch.object(cli_limits.time, 'time', return_value=now):
                self.assertIn('cutoff 10%', cli_limits.paused(harness.BACKENDS['codex']))
                self.settings['usage_cutoffs'] = {'codex-cli': {'five': 5, 'week': 5}}
                self.assertEqual(cli_limits.paused(harness.BACKENDS['codex']), '')   # lowered: gate re-reads
        # A different CLI (and a window the plan does not have) still runs.
        q2 = dict(five=None, week=50, resets=0, week_resets=0, limited={})
        with patch.object(cli_limits.time, 'time', return_value=now), \
                patch.object(cli_agents, 'quota', return_value=q2), \
                patch.object(cli_agents, 'ask_cli', return_value='ok') as ask, \
                patch.object(model_calls, 'log_call') as log:
            self.assertEqual(model_calls.ask('claude', [], [0, 0]), 'ok')
            ask.assert_called_once()
            self.assertNotIn('failed', [call.args[1] for call in log.call_args_list])

    def test_exhausted_and_limited_windows(self):
        now = 1800000000
        for connect, q, mention in (
                ('codex-cli', dict(five=0, week=50, resets=now + 60, week_resets=0), 'usage limit'),
                ('opencode-cli', dict(five=80, week=80, month=50, resets=0, week_resets=0, month_resets=0,
                                      limited={'month': True}), 'monthly limit reached')):
            self.enterContext(patch.dict(harness.BACKENDS, {'w': dict(connect=connect, api_model='m')}))
            with patch.object(cli_limits.time, 'time', return_value=now), \
                    patch.object(cli_agents, 'quota', return_value=q), \
                    patch.object(cli_agents, 'ask_cli') as ask:
                with self.assertRaisesRegex(cli_limits.Paused, mention):
                    model_calls.ask('w', [], [0, 0])
                ask.assert_not_called()
            if os.path.exists(cli_limits.path(connect)):
                os.remove(cli_limits.path(connect))

    def test_paused_skips_expired_triggers(self):
        now = 1800000000
        self.settings['usage_cutoffs'] = {'codex-cli': {'five': 10, 'week': 5}}
        state = {'reason': 'usage limit', 'until': now + 7200, 'cutoff_hold': [
            {'window': 'five', 'left': 9, 'limited': False, 'cutoff': 10, 'until': now - 1},
            {'window': 'week', 'left': 4, 'limited': False, 'cutoff': 5, 'until': now + 7200}]}
        with open(cli_limits.path('codex-cli'), 'w') as f:
            json.dump(state, f)
        with patch.object(cli_limits.time, 'time', return_value=now):
            self.assertNotEqual(cli_limits.paused(harness.BACKENDS['codex']), '')
            self.settings['usage_cutoffs'] = {'codex-cli': {'five': 10, 'week': 0}}
            self.assertEqual(cli_limits.paused(harness.BACKENDS['codex']), '')
            state['cutoff_hold'][0]['until'] = now + 600
            with open(cli_limits.path('codex-cli'), 'w') as f:
                json.dump(state, f)
            self.assertNotEqual(cli_limits.paused(harness.BACKENDS['codex']), '')

    def test_stale_reading_does_not_block(self):
        now = 1800000000
        q = dict(five=0, week=50, resets=now - 1, week_resets=0)
        with patch.object(cli_limits.time, 'time', return_value=now), \
                patch.object(cli_agents, 'quota', return_value=q), \
                patch.object(cli_agents, 'ask_cli', return_value='ok'):
            self.assertEqual(model_calls.ask('codex', [], [0, 0]), 'ok')
        self.assertFalse(os.path.exists(cli_limits.path('codex-cli')))

    def test_hold_is_not_logged_as_failed(self):
        q = dict(five=0, week=50, resets=0, week_resets=0)
        with patch.object(cli_agents, 'quota', return_value=q), \
                patch.object(cli_agents, 'ask_cli') as ask, \
                patch.object(model_calls, 'log_call') as log:
            with self.assertRaises(cli_limits.Paused):
                model_calls.ask('codex', [], [0, 0])
            ask.assert_not_called()
            self.assertEqual([call.args[1] for call in log.call_args_list], ['line', 'hold'])

    def test_helper_skips_stale_quota_reading(self):
        now = 1800000000
        q = dict(five=0, week=80, resets=now - 1, week_resets=0)
        with patch.object(helper, 'time', types.SimpleNamespace(time=lambda: now)), \
                patch.object(cli_agents, 'quota', return_value=q):
            self.assertIsNone(helper.too_little('claude'))

    def test_save_cutoffs_and_settings(self):
        saved = {}
        def load():
            base = dict(config.DEFAULTS, agents=[])
            base.update(saved)
            return base
        def save(s):
            saved.clear()
            saved.update(s)
        with patch.object(config, 'load', side_effect=load), patch.object(config, 'save', side_effect=save):
            self.assertIsNone(settings_api.save_settings({'usage_cutoffs': {'claude-cli': {'five': '12'}}}))
            self.assertEqual(saved['usage_cutoffs'], {'claude-cli': {'five': 12}})
            with self.assertRaises(ValueError):
                settings_api.save_settings({'usage_cutoffs': {'opencode-cli': {'month': 101}}})
            got = settings_api.save_cutoffs({'opencode-cli': {'month': 5}})
            self.assertEqual(got['opencode-cli'], {'five': 0, 'week': 0, 'month': 5})
            self.assertEqual(got['claude-cli'], {'five': 0, 'week': 0})


class SubscriptionView(unittest.TestCase):
    def test_usage_builds_subscriptions_and_omits_missing_windows(self):
        with tempfile.TemporaryDirectory() as d:
            h = Path(d, 'home')
            (h / '.codex').mkdir(parents=True)
            (h / '.codex' / 'auth.json').write_text('{}')
            settings = {'agents': [{'name': 'g', 'connect': 'agy-cli', 'api_model': 'gemini-4'},
                                   {'name': 'o', 'connect': 'opencode-cli', 'api_model': ''}],
                        'usage_cutoffs': {'claude-cli': {'five': 15}}}
            codex = {'plan': 'Plus', 'windows': [{'pct': 25, 'resets': 1800005000, 'mins': 10080}, None]}
            quota = lambda b, wait: (dict(five=70, week=80, resets=0, week_resets=0) if b['connect'] == 'agy-cli' else
                               dict(five=90, week=91, month=92, resets=0, week_resets=0, month_resets=0,
                                    limited={}, plan='Personal', src='OpenCode CLI', at=99))
            with patch.object(usage_limits.config, 'load', return_value=settings), \
                    patch.object(usage_limits.config, 'workers', return_value={}), \
                    patch.object(usage_limits.sessions, 'CODEX_HOMES', {'Codex': str(h / '.codex')}), \
                    patch.object(usage_limits.sessions, 'CLAUDE_HOMES', {}), \
                    patch.object(usage_limits, 'codex_limits', return_value=codex), \
                    patch.object(usage_limits.cli_limits, 'paused', return_value=''), \
                    patch.object(usage_limits.cli_agents, 'quota', side_effect=quota):
                u = usage_limits.usage()
            subs = {s['id']: s for s in u['subscriptions']}
            self.assertEqual(set(subs), {'codex-cli', 'agy-cli', 'opencode-cli'})
            self.assertEqual([w['id'] for w in subs['codex-cli']['windows']], ['week'])
            self.assertEqual(subs['codex-cli']['windows'][0]['left'], 75.0)
            self.assertEqual([w['id'] for w in subs['agy-cli']['windows']], ['five', 'week'])
            self.assertEqual([w['left'] for w in subs['agy-cli']['windows']], [70, 80])
            self.assertEqual([w['id'] for w in subs['opencode-cli']['windows']], ['five', 'week', 'month'])
            self.assertEqual([w['left'] for w in subs['opencode-cli']['windows']], [90, 91, 92])
            self.assertEqual(u['cutoffs']['claude-cli']['five'], 15)


if __name__ == '__main__':
    unittest.main()
