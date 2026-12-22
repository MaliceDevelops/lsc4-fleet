"""Live usage readings and holds that end early. Offline: the CLIs are fakes."""
import json, os, sys, tempfile, threading, time, unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lsc4fleet.core import config
from lsc4fleet.matching import claude_usage, cli_agents, cli_limits
from lsc4fleet.portal import usage_limits

TEXT = ('You are currently using your subscription\n\nCurrent session: 5% used · 27m of 5h · resets Dec 22, 8:40pm\n'
        'Current week (all models): 6.5% used · day 2 of 7 · resets Dec 28, 1am (No/Such_Zone)\n'
        'Current week (Opus): 90% used · resets Dec 28, 1am\n\n  57%  Start fresh\n')
NOW = datetime(2026, 12, 22, 16, 0).timestamp()


class Base(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(tempfile.TemporaryDirectory()).replace('\\', '/')
        self.enterContext(patch.object(config, 'STATE', self.home))
        self.enterContext(patch.object(cli_agents, 'CLAUDE_DIR', self.home))
        self.enterContext(patch.object(cli_agents, 'CLAUDE_CONFIG', self.home + '/.claude.json'))
        self.enterContext(patch.dict(claude_usage.WAIT, clear=True))
        self.enterContext(patch.dict(cli_limits.CHECKED, clear=True))
        self.enterContext(patch.object(claude_usage, 'NO_USAGE', set()))
        self.enterContext(patch.object(claude_usage.pinning, 'exe', return_value='claude'))
        self.settings = {'agents': [], 'usage_cutoffs': {}}
        self.enterContext(patch.object(config, 'load', lambda: self.settings))
        self.sign_in('one')

    def sign_in(self, who):
        Path(self.home, '.claude.json').write_text(json.dumps({'oauthAccount': {'accountUuid': who}}))

    def claude(self, text=TEXT, **more):
        out = json.dumps(dict(dict(result=text, num_turns=0, usage={'output_tokens': 0}), **more))
        return self.enterContext(patch.object(claude_usage.subprocess, 'run', return_value=SimpleNamespace(stdout=out)))


class Claude(Base):
    def test_the_text_of_usage(self):
        got = claude_usage.parse(TEXT, NOW)
        self.assertEqual({k: v['used'] for k, v in got.items()}, {'five': 5.0, 'week': 6.5})
        self.assertEqual(got['five']['resets'], datetime(2026, 12, 22, 20, 40).timestamp())
        self.assertEqual(got['week']['resets'], datetime(2026, 12, 28, 1, 0).timestamp())
        self.assertEqual(claude_usage.parse('Current session: 0% used', NOW), {'five': {'used': 0.0, 'resets': 0}})
        self.assertEqual(claude_usage.parse('Failed to load usage', NOW), {})

    def test_reset_times(self):
        late = datetime(2026, 12, 31, 23, 0).timestamp()
        for text, now, want in (('8:40pm', NOW, datetime(2026, 12, 22, 20, 40)), ('3pm', NOW, datetime(2026, 12, 23, 15)),
                                ('12am', NOW, datetime(2026, 12, 23)), ('Jan 3, 12:05pm', late, datetime(2027, 1, 3, 12, 5))):
            with self.subTest(text):
                self.assertEqual(claude_usage.reset_time(text, now), want.timestamp())
        for text in ('', None, 'soon', 'Foo 3, 1pm', 'Dec 40, 1pm'):
            self.assertEqual(claude_usage.reset_time(text, NOW), 0)

    def test_a_fresh_reading_is_not_asked_again_until_another_account_signs_in(self):
        self.enterContext(patch.object(time, 'time', return_value=NOW))   # TEXT's reset times are still ahead
        run = self.claude()
        self.assertTrue(claude_usage.refresh())
        self.assertTrue(claude_usage.refresh())
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][-1], '/usage')
        self.assertEqual(cli_agents.claude_quota()['five'], 95.0)
        self.sign_in('two')
        self.assertIsNone(cli_agents.claude_quota()['five'])   # the other account's reading says nothing of this one
        self.assertTrue(claude_usage.refresh())
        self.assertEqual(run.call_count, 2)
        self.assertNotIn('two', Path(self.home + cli_agents.CLAUDE_OWN).read_text())

    def test_a_claude_that_answers_with_a_model_is_asked_once(self):
        run = self.claude('I cannot', num_turns=1)
        self.assertFalse(claude_usage.refresh())
        claude_usage.WAIT.clear()
        self.assertFalse(claude_usage.refresh())
        self.assertEqual(run.call_count, 1)

    def test_a_failure_waits_before_the_next_try(self):
        run = self.claude('Failed to load usage')
        self.assertFalse(claude_usage.refresh())
        self.assertFalse(claude_usage.refresh())
        self.assertEqual(run.call_count, 1)
        run.side_effect = OSError('gone')
        claude_usage.WAIT.clear()
        self.assertFalse(claude_usage.refresh())


class Holds(Base):
    info = dict(connect='codex-cli', api_model='')

    def hold(self, connect='codex-cli', **more):
        until = time.time() + 86400
        state = dict(reason='usage limit: weekly usage 0% left', until=until,
                     cutoff_hold=[dict(window='week', left=0.0, limited=False, cutoff=0, until=until)])
        state.update(more)
        config.write(cli_limits.path(connect), {k: v for k, v in state.items() if v is not None})

    def recheck(self, q, info=None):
        cli_limits.CHECKED.clear()
        with patch.object(cli_agents, 'read_quota', return_value=q) as read:
            return cli_limits.recheck(info or self.info), read.call_count

    def test_a_hold_ends_when_the_usage_is_back(self):
        self.hold()
        self.assertEqual(self.recheck(dict(five=100, week=100)), ('', 1))
        self.assertFalse(os.path.exists(cli_limits.path('codex-cli')))

    def test_a_hold_stays_without_proof(self):
        for q in (None, dict(five=100, week=None), dict(five=100, week=0), dict(five=0, week=90),
                  dict(five=100, week=100, at=time.time() - 600)):   # (read before the hold was made)
            with self.subTest(q=q):
                self.hold()
                self.assertTrue(self.recheck(q)[0])
        self.settings['usage_cutoffs'] = {'codex-cli': {'week': 20}}
        self.assertTrue(self.recheck(dict(five=100, week=10))[0])

    def test_refusals_and_sign_in_errors_are_never_probed(self):
        for more in (dict(cutoff_hold=None), dict(cutoff_hold=None, until=0, reason='account or sign-in error')):
            self.hold(**more)
            reason, reads = self.recheck(dict(five=100, week=100))
            self.assertTrue(reason)
            self.assertEqual(reads, 0)

    def test_it_looks_only_every_few_minutes_and_an_error_keeps_the_hold(self):
        self.hold()
        with patch.object(cli_agents, 'read_quota', side_effect=RuntimeError('no answer')) as read:
            self.assertTrue(cli_limits.recheck(self.info))
            self.assertTrue(cli_limits.recheck(self.info))
        self.assertEqual(read.call_count, 1)


class Card(Base):
    def test_a_busy_cli_shows_its_last_reading_at_once(self):
        agy = dict(connect='agy-cli', api_model='')
        with patch.object(cli_agents, '_read_quota', return_value=dict(five=70, week=80, resets=0, week_resets=0)):
            first = cli_agents.quota(agy)
        ready, release = threading.Event(), threading.Event()

        def call():
            with cli_limits.request(agy):
                ready.set()
                release.wait(20)
        t = threading.Thread(target=call, daemon=True)
        t.start()
        self.assertTrue(ready.wait(5))
        try:
            with patch.object(cli_agents, '_read_quota', side_effect=AssertionError('read during a call')):
                self.assertEqual(cli_agents.quota(agy, wait=False), first)
                os.remove(cli_agents.reading_file('agy-cli'))
                with self.assertRaises(RuntimeError):
                    cli_agents.quota(agy, wait=False)
        finally:
            release.set()
            t.join(10)

    def test_a_held_codex_still_shows_its_windows(self):
        Path(self.home, 'auth.json').write_text('{}')
        Holds.hold(self)
        codex = {'plan': 'plus', 'windows': [{'pct': 100, 'resets': 0, 'mins': 10080}, None]}
        with patch.object(usage_limits.sessions, 'CODEX_HOMES', {'Codex': self.home}), \
                patch.object(usage_limits.sessions, 'CLAUDE_HOMES', {}), patch.object(config, 'workers', return_value={}), \
                patch.object(usage_limits, 'codex_limits', return_value=codex), \
                patch.object(cli_agents, 'read_quota', return_value=dict(five=100, week=0)):
            card, = usage_limits.usage()['subscriptions']
        self.assertEqual((card['windows'][0]['left'], card['error'], bool(card['paused'])), (0.0, '', True))


if __name__ == '__main__':
    unittest.main()
