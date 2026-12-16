"""config.py: settings saved before a preset was removed still run. Tests: python -I tests/test_config.py"""
import os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import config


class RemovedPreset(unittest.TestCase):
    def test_agent_made_with_a_removed_preset_keeps_its_worker(self):
        """Groq, xAI and Mistral left the Settings page on 12-15. An agent someone made with one keeps working: its
        address and model are its own settings, and an unknown preset reads as no preset (Settings shows "Custom")."""
        agent = dict(name='gq', preset='groq', connect='direct', base_url='https://api.groq.com/openai/v1/', api_model='m', keys=['GQ'])
        with mock.patch.object(config, 'keys', return_value={'GQ': 'k'}):   # never this PC's keys.json
            w = config.workers(dict(config.DEFAULTS, agents=[agent]))['gq']
        self.assertNotIn('groq', config.PRESETS)
        self.assertEqual((w['url'], w['api_model'], w['key']), ('https://api.groq.com/openai/v1/chat/completions', 'm', 'k'))


class SetUpRepos(unittest.TestCase):
    def test_an_old_cpp_clone_is_brought_up_to_main(self):
        """Set up repos fast-forwards state/cpp to the newest main when it sits on a clean main (PVCPC's #35); a
        detached or changed checkout is the fleet's (fresh_checkout keeps it detached at a batch's commit) and is left
        alone. A failed update is said and Set up repos goes on."""
        for branch, status, fail, moved in (('main\n', '', '', True), ('\n', '', '', False),
                                            ('main\n', ' M src/a.cpp\n', '', False), ('main\n', '', 'merge', True)):
            calls, said = [], []

            def git(*a, cwd=None, timeout=1800):
                calls.append(a[0])
                if a[0] == fail:
                    raise RuntimeError('git merge: Not possible to fast-forward, aborting.')
                return {'branch': branch, 'status': status}.get(a[0], '')
            with mock.patch.object(config, 'git', git):
                config.cpp_to_main(said.append)
            self.assertEqual(('fetch' in calls, 'merge' in calls), (moved, moved), (branch, status))
            self.assertEqual(bool(said), moved)
            if fail:
                self.assertIn('Not possible to fast-forward', said[-1])


if __name__ == '__main__':
    unittest.main()
