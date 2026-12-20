import os
import unittest
from unittest.mock import patch

from lsc4fleet.core import config
from lsc4fleet.matching import coverage_feedback, harness, moonshot


class MoonshotTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ('LSC4_FOCUSED_VARIANTS', 'LSC4_COVERAGE_FEEDBACK', 'LSC4_RECOVER_METADATA'):
            os.environ.pop(name, None)

    def flags(self):
        return harness.recovery_on(), coverage_feedback.enabled(), moonshot.enabled('LSC4_FOCUSED_VARIANTS')

    @patch('lsc4fleet.matching.moonshot.os.path.exists', return_value=True)
    @patch.object(config, 'git', side_effect=['moonshot\n', 'main', '', RuntimeError()])
    def test_branch_per_row_and_overrides(self, git, exists):
        with patch.object(config, 'keys', return_value={}):
            workers = config.workers(dict(moonshot_agents=['a'], agents=[
                dict(name='a', connect='direct', keys=['x', 'y']), dict(name='b', connect='direct')]))
        with moonshot.row(workers['a2']):
            self.assertEqual(self.flags(), (True,) * 3)
            with moonshot.row(workers['b']):
                self.assertEqual(self.flags(), (False,) * 3)
            with patch.dict(os.environ, LSC4_FOCUSED_VARIANTS='0'):
                self.assertEqual(self.flags(), (True, True, False))
        self.assertEqual(self.flags(), (False,) * 3)
        for _ in range(3):
            with moonshot.row(workers['a']):
                self.assertEqual(self.flags(), (False,) * 3)
        self.assertEqual(git.call_count, 4)

    def test_zip_and_manual_opt_in(self):
        with patch.object(os.path, 'exists', return_value=False), moonshot.row({'moonshot': True}):
            self.assertEqual(self.flags(), (False,) * 3)
            with patch.dict(os.environ, LSC4_COVERAGE_FEEDBACK='1'):
                self.assertEqual(self.flags(), (False, True, False))

    @patch.object(moonshot, 'on_branch', return_value=True)
    def test_trial_groups(self, branch):
        with patch.object(config, 'keys', return_value={}):
            info = config.workers(dict(moonshot_agents=['a'], moonshot_trials=['a'],
                                       agents=[dict(name='a', connect='direct')]))['a']
        self.assertIs(moonshot.trial(info, '82000000', 2048), info)
        with moonshot.row(info):
            self.assertIs(moonshot.trial(info, '82000000', 2044), info)
            rows = [moonshot.trial(info, '%08X' % a, 2048) for a in range(0x82000000, 0x82000014, 4)]
            groups = {r['trial_group']: r for r in rows}
            self.assertEqual(set(groups), set(range(5)))
            self.assertTrue(groups[1]['regional_assembly'])
            self.assertTrue(groups[2]['edit_protocol'])
            self.assertTrue(groups[3]['structural_challengers'])
            self.assertEqual(groups[4]['adaptive_budget'], 8)
            self.assertIsNone(groups[0]['adaptive_budget'])
            self.assertNotIn('trial_group', info)

    def test_settings_round_trip(self):
        with patch.object(config, 'write') as write:
            config.save({'moonshot_agents': ['a']})
            self.assertEqual(write.call_args.args[1]['moonshot_agents'], ['a'])
