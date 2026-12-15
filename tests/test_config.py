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


if __name__ == '__main__':
    unittest.main()
